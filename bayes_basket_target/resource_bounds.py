"""Fail-closed resource bounds for the isolated target lane.

The target lane is a no-live deployment, but its offline packets and SQLite
state are still inputs to a long-running workflow.  Keep parsing bounded and
reject growth before it can consume the host's memory or disk.  The shared
resident database is deliberately rejected; this module is target-only.
"""

from __future__ import annotations

import json
import os
import pickle
import resource as _resource
import shutil
import sqlite3
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, TypeVar

_T = TypeVar("_T")


class ResourceBoundError(ValueError):
    """Raised when a target input or target store exceeds its hard budget."""


MIB = 1024 * 1024
# Model-member and station fan-out receipts can be materially larger than the
# original 16 MiB envelope.  Keep the parser bounded but allow the 45-station
# historical/native packets to pass without a false resource blocker; node,
# RSS, database, WAL and free-space limits remain independent hard guards.
MAX_JSON_INPUT_BYTES = 64 * MIB
MAX_JSON_OUTPUT_BYTES = 16 * MIB
MAX_JSON_DEPTH = 32
# A canonical observation packet carries a bounded, fixed-width lineage
# record per observation.  The 16 MiB byte cap remains the primary bound, but
# the former 200k node cap rejected a legitimate 14k-row historical packet
# after observation_id/event_date/qc/evidence-role fields were added.  Keep a
# separate structural ceiling that is still comfortably bounded by the
# process-RSS and input/output byte limits.
MAX_JSON_NODES = 500_000
# 45 stations × all available native ensemble products × 28 settled
# station-days requires roughly 1.5-2 GiB in the append-only per-member
# schema.  Keep a hard local bound with ample headroom; WAL and RSS remain
# independently capped so a single transaction or process cannot approach
# this store-level ceiling.
# The append-only canonical migration chain intentionally retains replaced
# tables in the same isolated target database.  V10 crossed the historical
# 4 GiB ceiling while preserving every V9/V8/V7/V6 row, so keep the guard
# bounded but large enough for that audited history plus current facts.
#
# Raised to 12 GiB on 2026-08-12.  The 8 GiB ceiling was reached and stopped
# the whole chain: the store was 8.40 GiB, of which 2.86 GiB was ten
# generations of replaced canonical tables (v2..v13), retained by the
# migration chain and never pruned.  Those generations were exported and
# dropped -- v14/v15 remain for replay -- leaving 5.55 GiB, and the ceiling
# now sits far enough above that a rebuild of the largest table (the member
# archive doubles in place before its old copy is dropped) cannot trip it
# mid-migration, which is how the store crossed the old ceiling in the first
# place.  The guard is not the thing that grew; keep it a real bound.
#
# Raised to 16 GiB on 2026-08-17, for headroom rather than for a migration.
# The store reached 12.006 GiB -- six megabytes past the ceiling -- and every
# writer fail-closed: native ensemble ingress, resident P0 ingress and the
# post-cycle guard all stopped at 07:43Z, and the official capture, whose
# training commit shares this guard, died with it and left the served runs a
# day behind.  Nothing here was a leak; it is ordinary accumulation at roughly
# 250 MiB/day across the envelope, bridge-history and preselection tables.
# Four gigabytes is about a fortnight, which is deliberately short of
# comfortable: this ceiling exists to force a retention decision, not to be
# raised each time it is met.  The daemon now publishes remaining headroom as
# ``target_ssot_capacity`` and warns a gigabyte out, so the next approach is
# visible while there is still room to prune.
#
# Raised again to 18 GiB on 2026-08-20, and this time explicitly as a
# stopgap against this comment's own doctrine: the store crossed 16 GiB at
# 17.19 GB and every writer fail-closed mid-session.  The burn measured
# roughly 1.7 GiB/day since the last raise -- bridge history ~0.4, forward
# preselection plans ~0.13, envelopes and member lineage the rest -- so two
# gigabytes is about a day and a half, bought only to keep production alive
# while the retention decision this ceiling exists to force is actually
# taken.  The candidates are the two append-only JSON tables measured at
# 2.31 GB (basket_probability_bridge_history) and 2.75 GB
# (basket_p0_preselection_plan); retiring their cold rows needs a governance
# ruling because the append-only triggers are the constitution saying so,
# and a VACUUM to realise the space needs more free disk than the machine
# currently has.
# Raised to 20.5 GiB on 2026-08-21 by explicit user ruling, after the
# reclamation below had already been done and the store crossed 18 GiB a
# second time the same day.  Sized by the one constraint that is not a
# preference: a VACUUM needs roughly the store's own size free, so a ceiling
# above about 22 GB against 24.7 GB of free disk would make compaction
# permanently impossible -- and compaction is how a retention deletion turns
# into actual space.  This number keeps that door open and nothing more.
#
# It buys hours, not a fix, and the burn is structural rather than waste:
# every committed envelope also writes one bridge-history row and eleven
# bucket-probability rows, so basket_probability_bridge_bucket_probability
# stands at 1.70M rows against 154,745 envelopes and grows in lockstep.
# Measured 2026-08-21 across a 1.6-hour window while the probability chain
# was running unblocked: ~0.42 GB/hour.  At that rate this raise is worth
# roughly six hours.  The lever that actually works is a retention window on
# those two append-only tables, which needs the ruling their triggers exist
# to demand.
#
# What was reclaimed first, earlier the same day, so this is a raise on top
# of real recovery rather than instead of it:
#
#   * three superseded migration copies of the canonical fact table
#     (``canonical_ssot_fact_v14_replaced`` / ``_v15_replaced`` /
#     ``_retired_v1``, 236,975 rows) dropped: duplicate copies of a live
#     table are what AGENTS.md forbids retaining, so this needed no ruling;
#   * 18.0 GB of cold NWP raw bodies moved to an external volume, which is
#     the one use AGENTS.md sanctions for it -- asynchronous cold archive of
#     non-critical data, never a production dependency.  That freed the
#     internal disk a VACUUM needs, which had been the blocker: the guard
#     measures *file* size, so nothing short of a VACUUM lowers it, and a
#     VACUUM wants roughly the store's own size free;
#   * VACUUM INTO then compacted 19.36 GB to 18.66 GB, verified table for
#     table (116 tables, 325 indexes, zero row-count differences) before the
#     swap, with WAL restored afterwards.
#
# That recovery bought about ninety minutes at the measured burn, which is
# why the raise above followed it rather than replaced it.  The next
# approach has no free space left to reclaim: the migration copies are gone,
# the cold NWP lane is archived, and a VACUUM only returns freed pages, of
# which a freshly compacted store has none.  The lever left is retention.
#
# 2026-08-22: retention is what happened, and this raise is sized to what it
# recovered rather than to a forecast.  Fitting the maker fill model took
# thirteen mint passes to get past the artifact contract, and each pass is
# append-only, so ``basket_delta_v2_fill_artifact`` went from 7,291 rows to
# 521,865 -- 0.90 GB of artifact_json, of which one 79,136-row batch is the
# one that serves.  The twelve superseded batches (435,438 artifacts and
# 174,256 promotions) were deleted under a temporary trigger drop, the same
# surgery ``upgrade_fill_promotion_decision_constraint`` performs, and the
# triggers were restored inside the transaction.
#
# The guard measures file size, so those deletes do not lower it: they moved
# 1.61 GB (393,528 pages) onto the freelist instead.  A VACUUM would return
# it but wants the store's own size free and the internal disk holds 18 GB
# against a 22 GB store, and both NWP retention lanes audit to zero
# reclaimable bytes -- everything there is inside its window and referenced.
# So the ceiling rises to cover a file that already contains its own
# headroom: the next 1.61 GB of writes reuse freed pages and the file does
# not grow at all.  This is not the same as raising it against a store with
# no slack, which is what the paragraph above warns against.
#
# 23 GiB against a 22.13 GiB file leaves 0.87 GiB of file growth on top of
# the 1.61 GB of freed pages inside it -- about 2.4 GB of real headroom,
# which is more than the previous ceiling ever had.  When the internal disk
# can spare 23 GB again, a VACUUM returns the freelist and this should come
# straight back down to 21 GiB.
#
# Raised to 27 GiB on 2026-08-23 by explicit user ruling.  The paragraph above
# spent its headroom exactly as forecast and then some: the 1.61 GB freelist it
# was counting on is gone (``PRAGMA freelist_count`` is 0), the file is 22.994
# GiB against the 23 GiB ceiling, and the store is now dense -- so the VACUUM
# that paragraph promised would return the pages has nothing left to return.
# Deletion is the only thing that would make a compaction worth running, and
# that is the ruling the append-only triggers exist to demand.
#
# What is new, and what makes this raise urgent rather than routine, is the
# shape of the failure.  Previous approaches showed up as writers fail-closing
# loudly.  This one did not: the market websocket listener took SQLITE_FULL at
# 2026-08-22T04:51:22Z, fell into a shard-topology retry loop, and stayed alive
# and silent for twenty-eight hours while ``basket_official_ws_snapshot``,
# ``basket_official_ws_evidence_cache``, ``basket_order_state_snapshot`` and
# ``basket_confirmed_inventory_snapshot`` all stopped at that instant.  The
# resident kept cycling on day-old quotes the whole time.  A ceiling that stops
# an evidence lane without stopping the consumers of that lane is worse than
# one that fails closed, and that is the property to fix next -- not by raising
# this number again, but by making the capacity guard's ``blocked_fail_closed``
# state reach the quote lane's own health check.
#
# Sized by free disk rather than by burn, because free disk is now the smaller
# of the two.  Measured burn is 2.6 GiB/day (bridge history 0.70, envelopes
# 0.68, ws snapshots 0.16, preselection 0.06, the rest extrapolated on dbstat
# share) and that is with the quote lane dead -- it will be higher once it is
# writing again.  The internal disk holds 10.39 GiB free against a 22.994 GiB
# store, so +4 GiB is a day and a half and leaves 6.4 GiB of disk even if every
# byte of it is taken.  Anything larger would spend the room that any recovery
# needs.  Both reclamation lanes that funded the last two raises are exhausted:
# the migration copies are gone, and the NWP raw retention job now audits
# 36,710 bodies of which 36,710 are still referenced and deletes nothing.
#
# 2026-08-26: the 27 GiB ceiling filled in three days and the settlement truth
# sweep fail-closed on it at 2026-08-25T20:31Z -- 107 settled station-days with
# no truth row and nothing retrying them, every calibration cohort downstream
# starved.  This +2 GiB raise exists to restart that sweep, and it is the last
# one that can be sized this way: the disk holds 6.4 GiB free against a 27.0
# GiB store, so +2 GiB is about two days at the measured 0.8-1.4 GiB/day burn
# and anything larger spends the room a VACUUM-less recovery needs.  The
# freelist is 9 pages; there is nothing left to reclaim in-store, and the NWP
# native lane audits 54,277 bodies, all referenced.
#
# Where the bytes actually are (dbstat, 2026-08-26): bridge history 5.92 GiB,
# envelopes 5.72 GiB, preselection plans 3.03 GiB, ws snapshots 1.94 GiB.
# The first two are the same payload written twice -- every envelope row's
# JSON is copied verbatim into ``basket_probability_bridge_history
# .envelope_json``, row for row (35,194/40,438/15,496/13,934 on 08-22..25,
# identical in both tables) -- so the single biggest lever is to stop the
# duplicate write and let history rows reference the envelope by the
# ``envelope_content_sha256`` they already carry.  ``maker_shadow_order`` is
# the fastest-accelerating writer (124k -> 374k rows/day over four days) and
# has no retention.  Neither change belongs inside a capacity constant; both
# need a ruling.
#
# 2026-09-01: the store is 28.47 GiB against this 29 GiB ceiling -- 573 MB of
# headroom at a measured 659 MB/day, so about twenty-one hours.  This raise is
# the one the note above says cannot be sized this way, taken deliberately and
# on the operator's instruction, and it is bought time rather than a fix.  Say
# what it buys: +4 GiB permits 4.87 GB of growth against 14.98 GB of free disk,
# leaving 10.1 GB even if every byte is taken, which is about seven days.
#
# The duplicate write named above is fixed -- ``basket_probability_bridge_
# history.envelope_json`` is empty on every sampled row now, and that table has
# gone from 5.92 GiB to 0.28 GB.  ``maker_shadow_order`` decelerated on its own
# (374k rows/day on 08-25 to 16k on 08-31) and is 1.01 GB, still without
# retention, but it is no longer the grower.
#
# Where the growth is now (rows in the 24h to 2026-09-01T06Z, times sampled
# row size): ``basket_probability_envelope`` 17,690 rows / 188 MB, which is
# 64% of the 296 MB/day of payload; its dependents follow it one-for-one --
# regime artifacts 17,667, bridge history 17,690, and eleven bucket rows per
# history.  ws snapshots are 6,147 rows / 56 MB.
#
# And the envelope table is 90% restatement.  Measured on five stations for
# 2026-08-31: 578 committed P0 rows carrying 58 distinct probability vectors,
# 7.9x on KLGA and 16.7x on ZUUU.  P0 recompiles on every model update and
# commits a row whether or not the probabilities moved, so nine rows in ten
# say again what the store already holds.  Not fixable here either: an
# envelope is the probability authority and downstream selection binds to its
# checkpoint_id, so suppressing a write is a ruling about identity, not
# housekeeping.  It is the next raise's alternative and there is not another
# one after it -- a VACUUM needs 31 GB of scratch against 15 GB of disk, so
# nothing deleted in-store can give this file back.
#
# 2026-09-01, second raise of the day, on the operator's instruction.  The
# store is 28.65 GiB against the 33 GiB ceiling -- 4.67 GB at a rate that is
# now about 574 MB/day, so roughly eight days.  35 GiB permits 6.82 GB of
# growth against 12.08 GB of free disk, leaving 5.26 GB even if every byte is
# taken: about twelve days.  36 would have left 4.19 and 37 only 3.11, and
# disk headroom is the one thing that cannot be recovered without deleting
# files, so this stops at 35.
#
# The P0 restatement suppression shipped an hour ago and is measured: the P0
# write rate went from 278 rows an hour to single digits, ~85 MB/day.  That is
# 13% of the burn, not a solution -- P1 is the larger half of the envelope
# table (10,917 rows/day against P0's 6,666) and its re-clocking is
# load-bearing, because the staleness gate reads decision time.  De-duplication
# cannot fix this ceiling; the remaining levers are the row *width* (lineage_
# json is 95.5% of a row and one key, taf_nwp_live_compatibility_json, is 48.3%
# of that at a measured 33.9x duplication) and more disk, which is also the
# only way to make a VACUUM possible again -- it needs ~31 GB of scratch
# against 12 GB free, so nothing deleted in-store can give this file back.
#
# 2026-09-06, third raise, operator ruling "40g".  The store stood at
# 36.75 GiB with 831 MB of headroom against 35 GiB while the first live
# baskets were open, and the ceiling stops the whole pipeline when it binds
# (every model run reads stale the moment the guard refuses the write).
# 40 GiB permits ~3.9 GB of growth against 11.5 GB of free disk on the same
# volume, leaving ~7.6 GB; MIN_TARGET_FREE_BYTES below is still the hard
# floor the guard enforces on the volume itself.
#
# 2026-09-11, fourth raise, operator ruling "c".  The store is 38.18 GB
# against 42.95 GB -- 4.76 GB, and the free pages that had been absorbing
# the growth are spent (1.57 GB on 09-09, 77 MB now), so from here every
# new byte extends the file.  At the measured rate that is about six days.
# 48 GiB permits 13.35 GB of growth against 44.78 GB of free disk, leaving
# 31.4 GB even if every byte is taken: about nineteen days.  Disk is not
# the binding constraint it was at the last three raises -- today's
# archive.db compaction returned 5.56 GB and the retention lanes another
# 7.4 -- so this one is sized on time to act rather than on what the
# volume can spare.
#
# What the rate is made of, measured the same day over 24 hours: 239 MB of
# net table payload, of which basket_official_ws_snapshot is 72% (171.6
# MB).  It tripled from 56 MB/day on 09-01 and the cause is not that
# table: the three per-scope-per-cycle snapshots all rose together
# (ws/inventory/order_state 5,200 -> 28,127/26,212/26,212) while stations
# held at 45 and scopes moved 125 -> 151.  What changed is the production
# cycle, from 34.4 minutes to 7.7.  Every speed-up buys decisions and pays
# for them here, and nobody had costed that.
#
# The lever this raise is buying time for is the row width, not retention:
# 94.7% of a ws snapshot row is buckets_json and 59% of the row is
# ask_levels, whose depth runs to a median of 5 levels and a mean of 25.3.
# Measured against 745 real legs -- median 11 shares, p90 17, max 46 --
# no bucket of 3,274 needed more than 5 levels to fill, and only 0.3%
# would at the largest leg this book has ever taken.  Keeping five levels
# forward-only halves that table and takes 35% off the whole burn.  It is
# an append-only table with a dozen production readers, so it is a ruling,
# and it is the one that stops the next raise being needed.
#
# Raised 48 -> 56 GiB on 2026-09-16, on the user's instruction, with the
# depth ruling above still open.  The arithmetic it was chosen by:
#
#   file 47.30 GiB, ceiling 48 GiB      -> 0.70 GiB of headroom
#   measured burn 2.62 GiB/day          -> 6.4 hours to a fail-closed store
#   free disk 12 GiB, +6.9 GiB in the   -> ~19 GiB once the trash is emptied
#     trash from the same day's cleanup
#
# 56 GiB gives the store 8.7 GiB to grow into -- 3.3 days at the measured
# burn -- and leaves about 10 GiB of disk at the ceiling.  Raising further
# would spend the cleanup rather than the surplus: the free-space guard
# (MIN_TARGET_FREE_BYTES) would then be what fail-closes writes instead of
# this number, which is the same outage wearing a less obvious name.
#
# So this buys days, not a fix.  The fix is still the one named above --
# five ask levels, forward-only, halving the table that is 72% of the burn
# -- and it is a ruling because the table is append-only with a dozen
# readers.  Until it is taken, this constant comes back every few days.
#
# Raised 56 -> 60 GiB on 2026-09-19, on the user's instruction, together with
# the ruling that retires the class-A rows written before 2026-09-05 (P0
# preselection plans, probability envelopes, update proofs, regime artifacts,
# decisions, inventory/order-state snapshots, the v16 fact copy).  At the
# raise the file was 55.0 GiB with 0.99 GiB left and burning 3-4 GiB a day,
# about six hours from a fail-closed store.  The retirement puts ~17 GiB of
# pages on the freelist, which the file reuses before it grows again, so the
# four GiB added here are headroom for the retirement to land, not a new
# rate of disk spend.
#
# Raised 60 -> 64 GiB on 2026-09-25 to lift a fail-closed store: the file
# reached 64,432,259,072 bytes with no free pages at about 23:40Z on 09-24,
# 7.7 MB over the ceiling, and every writer (P0/P0-M/P1, regime, market,
# decisions) stopped.  The 09-19 retirement's freelist is spent: the file
# went 55.0 -> 60.0 GiB and reused the freed pages in 5.5 days, roughly
# 2.5-3 GiB a day.  Free disk is 19 GiB; four GiB of growth leaves 15 GiB at
# the ceiling, and buys about a day and a half.  The five-ask-level ruling
# above is still the fix.
#
# Raised 64 -> 68 GiB on 2026-09-25, on the user's instruction ("照办"),
# ahead of the next fail-close rather than after it.  Measured the same
# morning by rowid-sampled table sizes (within 0.5% of the file): the burn
# is not 2.5-3 GiB a day but 6.27 / 5.28 / 4.95 GB on 09-22/23/24 -- the
# 42.5 GiB rebuild of 09-21 reached 60 GiB in 3.6 days -- and half of it is
# basket_p0_preselection_plan (24-28k rows a day at 80-130 KB).  Charter 218
# took the in-row duplicate lineage and audit out of those rows (-26% a row,
# about 0.8 GB a day), which leaves roughly 4.2-5.5 GB a day against 3.9 GB
# of headroom at 03:02Z: a fail-closed store around 21Z-01Z.  68 GiB permits
# about 8 GB of growth against 17 GiB of free disk, leaving ~13 GiB at the
# ceiling: bought time again.  The next lever is the plan restated whole
# every cycle -- 95% of consecutive same-scope plans carry unchanged
# probabilities -- which is the ruling that stops these raises.
#
# Raised 68 -> 70 GiB on 2026-09-27 to reopen the fail-closed store the user
# reported, and sized for charter 237 to land rather than for the burn.  The
# file reached this ceiling and every writer stopped: the resident's receipt
# read ``target_ssot_writer_open_failed:target_database_bytes_exceeded``,
# the settlement-truth and AWC-observation sweeps failed on this guard,
# ECMWF and AIGEFS member rows stopped landing, and the D+1 P0 supply went
# fleet-expired (45 listed, 0 fresh, the last one expired 12:43:50Z).
#
# Charter 237 moves the aged rows of seven tables to the cold tier, but a
# delete only puts pages on the freelist and this guard measures the file, so
# moving rows cannot reopen a store whose file already sits on the ceiling --
# the 08-22 and 09-19 situation again, a file that contains its own headroom.
# Two GiB lets the writers back in while the first offload runs (about ten
# hours at the full-speed 4.5-5.5 GB/day); after it lands they reuse the
# freed pages and the file does not grow until those are spent, and the daily
# job moves each day's aged rows as they leave their windows.  So this is disk
# spent only if the offload does not run.  If the daily moves fall behind the
# writes, the levers are the open rulings -- the finer OOS-evaluation
# retention and five ask levels -- not another raise.
#
# Raised 70 -> 72 GiB on 2026-10-13, on the user's ruling (「桥接+精细保留」),
# as a bridge only.  In-use pages reached 70 GiB at 06:26Z with no free page
# and every writer stopped; the cold move had nothing left to move (every
# policy table sat inside its hot window) against ~2.2 GiB/day of payload.
# The same ruling takes the finer OOS-evaluation retention named above:
# ~72% of the evaluation rows score only days a newer row of the same key
# re-scored, ~5 GiB.  Once that lands this constant returns to 70 GiB.
#
# Returned to 70 GiB the same day on the user's instruction (「上限回 70 GiB，
# 重启」): the superseded move took 436k rows / 2.84 GiB off, in-use pages
# 66.97 GiB with 3.11 GiB free; the ~0.6 GiB left goes on the nightly run.
#
# Raised 70 -> 72 GiB again on 2026-10-19, a bridge on the user's ruling
# (「像 10-13 那样临时桥接：SSOT 上限 70→72 GiB，走重启脚本生效；然后查清理口径，
# 腾出空间后再回 70 GiB」).  In-use pages reached 70 GiB at ~23:2xZ 10-18 and every
# writer stopped; moving the deterministic-physics table (~44 MB, charter 267
# 补记八) out of the SSOT did not hold past one cycle at ~425 MB/day of growth.
# Returns to 70 GiB once the cleanup frees the room.
# Raised 72 -> 74 GiB on 2026-10-26, a bridge on the user's ruling
# (「桥接72→74+查口径」): in use 70.99/72 GiB, ~2.5 GiB/day in against ~1.3
# moved cold (OOS evaluations 0.57, envelopes 0.42, preselection 0.41,
# training facts 0.38); the cold offload had refused every table since one
# WAL yield interrupted its plan.  Back to 72 GiB once the inflow is cut.
# Raised 74 -> 100 GiB on 2026-10-29, a bridge on the user's ruling
# (「桥接上限到100」).  The store sat at 74.00 GiB in use with no free page
# and every writer stopped; the whole-store rebuild of the same day (two
# leaf pages handed out twice at the 10-27 ceiling hit) compacted rows to
# ~65 GiB before secondary indexes, so 74 would have left a day or two.  The
# project, store included, now lives on the external disk
# (/Volumes/weather_data/weather, user 「将整个项目全部移动至外置硬盘」), which
# has terabytes free, so the ceiling is no longer bounded by the volume.
# Raised 100 -> 110 GiB on 2026-11-07, on the user's ruling (「2」: move
# archive.db back to the external disk).  The store went back on the SSD hot
# tier on 10-29 and hit 100 GiB in use at ~07:00Z 11-07 with 1.9 GiB of SSD
# left, so every writer stopped and the ceiling could not be raised in place.
# Moving the 20 GiB archive.db off the SSD frees the room; +10 GiB keeps
# roughly 13 GiB of the SSD free for swap (8 GiB RAM, swap reached 7 GiB the
# same morning) and the WAL.  It is a bound on the SSD, not on the store's
# needs: net growth is ~1 GiB/day, so this is about ten days.
MAX_TARGET_DB_BYTES = 112640 * MIB
# The native/P1 target SSOT is append-heavy (45 stations × member lineage).
# Permit a bounded 512 MiB WAL so normal no-live cycles do not self-block;
# SQLite checkpointing, database bytes, RSS and free-space guards remain hard.
MAX_TARGET_WAL_BYTES = 512 * MIB
MAX_TARGET_RESEARCH_RAW_BYTES = 1024 * MIB
MAX_TARGET_RESEARCH_RAW_FILES = 100_000
MIN_TARGET_FREE_BYTES = 512 * MIB
# A full 45-station target cycle may hold the independently bounded SSOT,
# native-member lineage and working decode buffers at once.  Keep the runtime
# hard stop aligned with the 4 GiB target-store budget; every input, WAL and
# free-space guard remains independently bounded.
MAX_TARGET_PROCESS_RSS_BYTES = 4096 * MIB
MAX_INPUT_FILES_PER_BATCH = 4096
MAX_WS_EVIDENCE_CACHE_SCOPES = 512
MAX_WS_EVIDENCE_CACHE_ROW_BYTES = 512 * 1024
# How many days of scopes the evidence cache keeps.
#
# The cache is a working set, not an archive: one row per live scope, upserted
# in place, and the market history it summarises lives in
# ``basket_official_ws_snapshot``.  Nothing ever aged out of it, so it filled
# with 20 event days of scopes -- 2026-07-27 onward -- and hit the 512 ceiling.
# At that point every new scope is refused, which fails the whole ingress
# closed: on 2026-08-19 the resident wrote no quote at all, and the only
# station-days with a book were the ones still early enough to be served by
# the forward pre-selection path.  The Asia-Pacific stations, whose event day
# had already begun, had none -- so P1 could not price a single one of them.
#
# The window is the subscription's own, plus a day either side: the WS
# catalogue carries yesterday through two days ahead, and a scope outside that
# has no reader.  Forty-five stations across five days is 225 rows against a
# 512 ceiling, which leaves the ceiling doing what it is for -- catching a
# runaway -- rather than throttling the steady state.
WS_EVIDENCE_CACHE_RETAIN_DAYS = 3


def _process_rss_bytes() -> int:
    """Return this process' conservative peak RSS in bytes.

    ``ru_maxrss`` is reported in bytes on macOS and KiB on Linux.  Using the
    peak rather than a potentially unavailable instantaneous probe is
    intentional: once a target process has crossed the budget it must fail
    closed instead of continuing to allocate more memory.
    """

    try:
        peak = int(_resource.getrusage(_resource.RUSAGE_SELF).ru_maxrss)
    except (AttributeError, OSError, TypeError, ValueError) as exc:
        raise ResourceBoundError("target_process_memory_probe_unavailable") from exc
    if peak < 0:
        raise ResourceBoundError("target_process_memory_probe_invalid")
    return peak if sys.platform == "darwin" else peak * 1024


def assert_process_memory_budget(
    *,
    projected_bytes: int = 0,
    limit: int = MAX_TARGET_PROCESS_RSS_BYTES,
) -> int:
    """Fail closed before/after a bounded operation can grow process RSS."""

    current = _process_rss_bytes()
    if current + max(0, int(projected_bytes)) > int(limit):
        raise ResourceBoundError("target_process_memory_budget_exceeded")
    return current


def _bounded_bytes(path: Path, *, limit: int) -> bytes:
    path = Path(path).expanduser().resolve()
    try:
        size = int(path.stat().st_size)
    except OSError as exc:
        raise ResourceBoundError("target_input_stat_failed") from exc
    if size > int(limit):
        raise ResourceBoundError("target_input_bytes_exceeded")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ResourceBoundError("target_input_read_failed") from exc
    if len(data) > int(limit):
        raise ResourceBoundError("target_input_bytes_exceeded")
    return data


def _check_json_shape(
    value: Any,
    *,
    depth: int = 0,
    nodes: list[int] | None = None,
    max_nodes: int = MAX_JSON_NODES,
) -> None:
    if nodes is None:
        nodes = [0]
    nodes[0] += 1
    if nodes[0] > int(max_nodes):
        raise ResourceBoundError("target_json_nodes_exceeded")
    if depth > MAX_JSON_DEPTH:
        raise ResourceBoundError("target_json_depth_exceeded")
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ResourceBoundError("target_json_key_invalid")
            _check_json_shape(
                child, depth=depth + 1, nodes=nodes, max_nodes=max_nodes
            )
    elif isinstance(value, list):
        for child in value:
            _check_json_shape(
                child, depth=depth + 1, nodes=nodes, max_nodes=max_nodes
            )


def load_bounded_json(
    path: Path | str,
    *,
    limit: int = MAX_JSON_INPUT_BYTES,
    max_nodes: int = MAX_JSON_NODES,
) -> Any:
    """Load a JSON input only after size and structural limits pass."""

    try:
        raw = _bounded_bytes(Path(path), limit=limit)
        assert_process_memory_budget(projected_bytes=min(int(limit) * 4, 64 * MIB))
        value = json.loads(raw.decode("utf-8"))
    except ResourceBoundError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
        raise ResourceBoundError("target_json_invalid") from exc
    _check_json_shape(value, max_nodes=max_nodes)
    assert_process_memory_budget()
    return value


# Verified file contents, by the identity of the file they were read from.
#
# The resident NWP rotation advances sixty-odd scopes a poll, one call each,
# and every call re-read and re-verified the same two documents several times
# over: the official native inbox (4.7 MB, bounded-shape walk plus content
# hash, about 70 ms) on the arrival drain, the packet probe and the capture's
# staleness check, and the registry snapshot (2.9 MB, about 45 ms) on the
# export staleness check, the reuse read and the scope read.  Measured
# 2026-09-15: those reads were about 60% of a call, and the poll held the
# resident's single writer turn for three and a half minutes while a
# production cycle waited behind it.
#
# Keyed on the loader's namespace and the file's path, inode, size and mtime,
# and stored only when that identity is the same after the read as before it,
# so a file replaced mid-read is simply read again next time.  Every publisher
# of these files writes a new file and renames it into place, which changes
# the inode.  Stored pickled and handed back unpickled, so a caller mutating
# its copy cannot reach the next caller.  A loader that raises stores nothing.
_VERIFIED_FILE_CACHE: "OrderedDict[tuple[str, str, int, int, int], bytes]" = (
    OrderedDict()
)
_VERIFIED_FILE_CACHE_LOCK = threading.Lock()
VERIFIED_FILE_CACHE_ENTRIES = 8


def file_identity(path: Path | str) -> tuple[str, int, int, int] | None:
    """``(resolved path, inode, size, mtime_ns)``, or None if it cannot be read."""

    try:
        resolved = Path(path).expanduser().resolve()
        stat = resolved.stat()
    except OSError:
        return None
    return (str(resolved), stat.st_ino, stat.st_size, stat.st_mtime_ns)


def load_verified_file_cached(
    path: Path | str,
    loader: Callable[[Path], _T],
    *,
    namespace: str,
) -> _T:
    """``loader(path)``, answered from memory while the file is unchanged.

    ``namespace`` names what the loader verifies: two loaders of one file
    with different checks must not answer for each other.
    """

    resolved = Path(path).expanduser().resolve()
    before = file_identity(resolved)
    key = None if before is None else (str(namespace), *before)
    if key is not None:
        with _VERIFIED_FILE_CACHE_LOCK:
            blob = _VERIFIED_FILE_CACHE.get(key)
            if blob is not None:
                _VERIFIED_FILE_CACHE.move_to_end(key)
        if blob is not None:
            return pickle.loads(blob)
    value = loader(resolved)
    if key is not None and file_identity(resolved) == before:
        blob = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
        with _VERIFIED_FILE_CACHE_LOCK:
            _VERIFIED_FILE_CACHE[key] = blob
            _VERIFIED_FILE_CACHE.move_to_end(key)
            while len(_VERIFIED_FILE_CACHE) > VERIFIED_FILE_CACHE_ENTRIES:
                _VERIFIED_FILE_CACHE.popitem(last=False)
    return value


def bounded_json_bytes(
    value: Any,
    *,
    limit: int = MAX_JSON_OUTPUT_BYTES,
    max_nodes: int = MAX_JSON_NODES,
) -> bytes:
    """Serialize JSON and reject an oversized evidence/output packet."""

    try:
        raw = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ResourceBoundError("target_json_output_invalid") from exc
    if len(raw) > int(limit):
        raise ResourceBoundError("target_json_output_bytes_exceeded")
    _check_json_shape(value, max_nodes=max_nodes)
    assert_process_memory_budget(projected_bytes=len(raw))
    return raw


def write_bounded_json(
    path: Path | str,
    value: Any,
    *,
    limit: int = MAX_JSON_OUTPUT_BYTES,
    max_nodes: int = MAX_JSON_NODES,
) -> None:
    """Atomically write a bounded JSON artifact without retaining duplicates."""

    destination = Path(path).expanduser().resolve()
    raw = bounded_json_bytes(value, limit=limit, max_nodes=max_nodes)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.tmp.{os.getpid()}")
    try:
        temporary.write_bytes(raw)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def write_bounded_json_if_changed(
    path: Path | str,
    value: Any,
    *,
    limit: int = MAX_JSON_OUTPUT_BYTES,
    max_nodes: int = MAX_JSON_NODES,
) -> bool:
    """Atomically write JSON only when its canonical bytes changed.

    Resident producers call this on every bounded poll.  Avoiding an
    ``os.replace`` for identical evidence is part of the zero-write contract:
    unchanged provider data must not churn SSD blocks, mtimes, downstream
    watchers, or lineage.
    """

    destination = Path(path).expanduser().resolve()
    raw = bounded_json_bytes(value, limit=limit, max_nodes=max_nodes)
    if destination.is_file():
        try:
            if int(destination.stat().st_size) == len(raw) and destination.read_bytes() == raw:
                return False
        except OSError as exc:
            raise ResourceBoundError("target_existing_json_read_failed") from exc
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.tmp.{os.getpid()}")
    try:
        temporary.write_bytes(raw)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def _database_path_from_connection(conn: sqlite3.Connection) -> Path | None:
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
    except sqlite3.Error:
        return None
    if not row or not row[2] or str(row[2]) == ":memory:":
        return None
    return Path(str(row[2])).expanduser().resolve()


def _filesystem_free_bytes(path: Path) -> int:
    candidate = path
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return int(shutil.disk_usage(candidate).free)


def _header_free_page_bytes(path: Path) -> int:
    """Freelist bytes as the main file's header states them.

    In WAL mode page 1 may be newer in the WAL than in the file, so this can
    lag a checkpoint: it under-counts pages freed since (conservative) and
    over-counts pages reused since, which ``max_page_count`` still bounds
    physically.  The fallback for ``_free_page_bytes`` when the store cannot
    be opened; a connection-level caller passes ``PRAGMA freelist_count``.
    """

    try:
        with path.open("rb") as handle:
            header = handle.read(100)
    except OSError:
        return 0
    if len(header) < 40 or not header.startswith(b"SQLite format 3\x00"):
        return 0
    page_size = int.from_bytes(header[16:18], "big")
    if page_size == 1:
        page_size = 65536
    return int.from_bytes(header[36:40], "big") * page_size


def _free_page_bytes(path: Path) -> int:
    """Freelist bytes as every connection sees them: ``PRAGMA freelist_count``
    through a short read-only connection, which reads page 1 from the WAL.

    The header alone is not enough (2026-10-09 00:00Z-01:00Z): the cold
    offload had freed 1.75 GB of pages, but a reader held the WAL at a frame
    before that page 1, the passive checkpoint could not copy it, the header
    kept saying zero free pages, and every path-level caller of the gate --
    the market ingress, the P0/P0-M/P1 ingress -- failed closed on
    ``target_database_bytes_exceeded`` for an hour while the writers' own
    view had 1.75 GB to reuse.  Falls back to the header when the store
    cannot be opened.
    """

    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1.0)
    except sqlite3.Error:
        return _header_free_page_bytes(path)
    try:
        conn.execute("PRAGMA busy_timeout=1000")
        page_size = int(conn.execute("PRAGMA page_size").fetchone()[0] or 0)
        freelist = int(conn.execute("PRAGMA freelist_count").fetchone()[0] or 0)
    except (sqlite3.Error, TypeError, ValueError):
        return _header_free_page_bytes(path)
    finally:
        conn.close()
    if page_size <= 0:
        return _header_free_page_bytes(path)
    return freelist * page_size


def assert_target_db_capacity(
    db_path: Path | str,
    *,
    projected_bytes: int = 0,
    min_free_bytes: int = MIN_TARGET_FREE_BYTES,
    free_page_bytes: int | None = None,
) -> Path:
    """Reject shared-live paths and target DB/WAL growth beyond hard limits.

    The ceiling is on *live* pages -- the file less its freelist.  A delete
    only puts pages on the freelist and every later write reuses them before
    the file grows, so measuring the file meant a store that reached the
    ceiling could never be reopened by retention or the cold offload, only
    by raising the ceiling (eleven raises 2026-08-22..09-27; fail-closed
    again 2026-10-06 04:07Z).  Physical growth stays bounded by the
    ``max_page_count`` the connection guard sets.
    """

    candidate = Path(db_path).expanduser()
    if candidate.name == ":memory:":
        return candidate
    resolved = candidate.resolve()
    # Import lazily to avoid a module cycle with the database boundary.
    from .database import SHARED_LIVE_DB

    if resolved == SHARED_LIVE_DB:
        raise ResourceBoundError("target_resource_guard_shared_live_database")
    size = int(resolved.stat().st_size) if resolved.is_file() else 0
    wal = resolved.with_name(resolved.name + "-wal")
    shm = resolved.with_name(resolved.name + "-shm")
    wal_size = int(wal.stat().st_size) if wal.is_file() else 0
    shm_size = int(shm.stat().st_size) if shm.is_file() else 0
    if free_page_bytes is None:
        free_page_bytes = _free_page_bytes(resolved) if size else 0
    live = max(0, size - max(0, int(free_page_bytes)))
    if live + max(0, int(projected_bytes)) > MAX_TARGET_DB_BYTES:
        raise ResourceBoundError("target_database_bytes_exceeded")
    if wal_size > MAX_TARGET_WAL_BYTES:
        raise ResourceBoundError("target_database_wal_bytes_exceeded")
    if _filesystem_free_bytes(resolved.parent) < max(0, int(min_free_bytes)) + max(0, int(projected_bytes)):
        raise ResourceBoundError("target_database_min_free_space_guard")
    return resolved


#: Where a long SSOT reader that is not production yields (2026-10-16).
#: Below MAX_TARGET_WAL_BYTES, so the reader lets go before a production
#: writer (re)open needs the truncating checkpoint it would otherwise block.
READER_YIELD_WAL_BYTES = 384 * MIB


def install_wal_yield(
    conn: sqlite3.Connection,
    db_path: Path | str,
    *,
    line_bytes: int = READER_YIELD_WAL_BYTES,
    every_ops: int = 20_000,
) -> dict[str, bool]:
    """Interrupt ``conn``'s statements once the database's WAL is past
    ``line_bytes`` (checked at most once a second); the returned flag says
    whether it did.

    A reader that runs its statements to the end whatever the WAL does holds
    an old snapshot while writers keep appending: 10-15 20:02-20:09Z and
    10-16 03:42-03:51Z the board readings' l4_lane reading did, the WAL
    passed 512 MiB behind it, and production failed closed every 15 s until
    it finished.  An interrupted statement raises ``sqlite3.OperationalError``;
    the caller keeps what it had and asks again on its next run.
    """

    wal = Path(str(db_path) + "-wal")
    checked = [0.0, False]
    state = {"yielded": False}

    def handler() -> int:
        now = time.monotonic()
        if now - checked[0] >= 1.0:
            checked[0] = now
            try:
                checked[1] = wal.stat().st_size > int(line_bytes)
            except OSError:
                checked[1] = False
        if checked[1]:
            state["yielded"] = True
            return 1
        return 0

    conn.set_progress_handler(handler, int(every_ops))
    return state


def wait_for_wal_under(
    db_path: Path | str,
    line_bytes: int,
    max_wait_sec: float,
    *,
    poll_sec: float = 15.0,
) -> bool:
    """Whether the database's WAL file came under ``line_bytes`` within
    ``max_wait_sec``.

    A background reader that has just yielded to the writer waits here
    before its next read instead of starting one into the same WAL: the
    resident truncates it within a minute once no reader holds it.  On
    2026-10-17 the research render and the board readings yielded section
    after section, each finding the WAL still past the line the previous
    one had just let go of.  Never opens the database.
    """

    wal = Path(str(db_path) + "-wal")
    deadline = time.monotonic() + max(0.0, float(max_wait_sec))
    while True:
        try:
            size = wal.stat().st_size
        except OSError:
            return True
        if size <= int(line_bytes):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(max(0.5, float(poll_sec)))


def checkpoint_target_wal_once_if_oversized(
    conn: sqlite3.Connection,
    *,
    limit: int = MAX_TARGET_WAL_BYTES,
) -> dict[str, Any]:
    """Boundedly reclaim an oversized isolated-target WAL exactly once.

    This is deliberately a connection preflight rather than a path-level
    cleanup.  SQLite itself must confirm that no reader/writer prevents a
    truncating checkpoint; the WAL is never unlinked or bypassed.  Any busy,
    locked, active-transaction, or still-oversized result remains fail closed.
    """

    path = _database_path_from_connection(conn)
    if path is None:
        return {
            "state": "not_file_backed",
            "attempted": False,
            "wal_bytes_before": 0,
            "wal_bytes_after": 0,
        }
    from .database import SHARED_LIVE_DB

    if path == SHARED_LIVE_DB:
        raise ResourceBoundError("target_resource_guard_shared_live_database")
    wal = path.with_name(path.name + "-wal")
    before = int(wal.stat().st_size) if wal.is_file() else 0
    if before <= int(limit):
        return {
            "state": "within_budget",
            "attempted": False,
            "wal_bytes_before": before,
            "wal_bytes_after": before,
        }
    if conn.in_transaction:
        raise ResourceBoundError("target_database_wal_checkpoint_transaction_active")
    try:
        query_only = int(conn.execute("PRAGMA query_only").fetchone()[0] or 0)
        journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0] or "").strip().lower()
    except sqlite3.Error as exc:
        raise ResourceBoundError("target_database_wal_checkpoint_probe_failed") from exc
    if query_only != 0:
        raise ResourceBoundError("target_database_wal_bytes_exceeded")
    if journal_mode != "wal":
        raise ResourceBoundError("target_database_wal_checkpoint_mode_invalid")

    previous_busy_timeout = 0
    try:
        previous_busy_timeout = int(conn.execute("PRAGMA busy_timeout").fetchone()[0] or 0)
        conn.execute("PRAGMA busy_timeout=0")
        row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    except sqlite3.Error as exc:
        message = str(exc).lower()
        reason = (
            "target_database_wal_checkpoint_busy"
            if "busy" in message or "locked" in message
            else "target_database_wal_checkpoint_failed"
        )
        raise ResourceBoundError(reason) from exc
    finally:
        try:
            conn.execute(f"PRAGMA busy_timeout={max(0, previous_busy_timeout)}")
        except sqlite3.Error:
            pass

    if not row or len(row) < 3:
        raise ResourceBoundError("target_database_wal_checkpoint_result_invalid")
    busy, log_frames, checkpointed_frames = (int(row[0]), int(row[1]), int(row[2]))
    if busy != 0:
        raise ResourceBoundError("target_database_wal_checkpoint_busy")
    after = int(wal.stat().st_size) if wal.is_file() else 0
    if after > int(limit):
        raise ResourceBoundError("target_database_wal_bytes_exceeded_after_checkpoint")
    return {
        "state": "checkpointed",
        "attempted": True,
        "wal_bytes_before": before,
        "wal_bytes_after": after,
        "log_frames": log_frames,
        "checkpointed_frames": checkpointed_frames,
    }


def assert_target_raw_retention_budget(
    output_root: Path | str,
    *,
    bytes_needed: int = 0,
    limit: int = MAX_TARGET_RESEARCH_RAW_BYTES,
    min_free_bytes: int = MIN_TARGET_FREE_BYTES,
) -> int:
    """Reject aggregate raw growth or insufficient free space before writes."""

    root = Path(output_root).expanduser().resolve()
    retained = 0
    retained_files = 0
    retained_dirs = 0
    if root.is_dir():
        for current, directories, files in os.walk(
            root,
            followlinks=False,
        ):
            directories[:] = [
                name
                for name in directories
                if not (Path(current) / name).is_symlink()
            ]
            retained_dirs += len(directories)
            if retained_dirs > MAX_TARGET_RESEARCH_RAW_FILES:
                raise ResourceBoundError(
                    "target_raw_retention_entry_count_exceeded"
                )
            for name in files:
                path = Path(current) / name
                if path.is_symlink():
                    continue
                retained_files += 1
                if retained_files > MAX_TARGET_RESEARCH_RAW_FILES:
                    raise ResourceBoundError(
                        "target_raw_retention_file_count_exceeded"
                    )
                try:
                    retained += int(path.stat().st_size)
                except OSError as exc:
                    raise ResourceBoundError(
                        "target_raw_retention_stat_failed"
                    ) from exc
    if retained + max(0, int(bytes_needed)) > int(limit):
        raise ResourceBoundError("target_raw_aggregate_retention_budget_exceeded")
    if _filesystem_free_bytes(root) < max(0, int(min_free_bytes)) + max(0, int(bytes_needed)):
        raise ResourceBoundError("target_raw_min_free_space_guard")
    return retained


def inspect_target_resource_budget(
    db_path: Path | str,
    *,
    raw_root: Path | str | None = None,
) -> dict[str, Any]:
    """Return a read-only resource snapshot for the isolated target lane.

    This function deliberately does not clean, compact, or mutate anything.
    It gives readiness a single bounded view of the target database, WAL,
    research raw corpus, and filesystem headroom so a report cannot confuse
    target growth with the protected resident production database.
    """

    candidate = Path(db_path).expanduser()
    resolved = candidate.resolve() if candidate.name != ":memory:" else candidate
    violations: list[str] = []
    db_bytes = int(resolved.stat().st_size) if resolved.is_file() else 0
    wal = resolved.with_name(resolved.name + "-wal") if resolved.name != ":memory:" else resolved
    shm = resolved.with_name(resolved.name + "-shm") if resolved.name != ":memory:" else resolved
    wal_bytes = int(wal.stat().st_size) if wal.is_file() else 0
    shm_bytes = int(shm.stat().st_size) if shm.is_file() else 0
    db_free_page_bytes = _header_free_page_bytes(resolved) if db_bytes else 0
    db_live_bytes = max(0, db_bytes - db_free_page_bytes)
    if db_live_bytes > MAX_TARGET_DB_BYTES:
        violations.append("target_database_bytes_exceeded")
    if wal_bytes > MAX_TARGET_WAL_BYTES:
        violations.append("target_database_wal_bytes_exceeded")

    raw_resolved: Path | None = None
    raw_bytes = 0
    raw_file_count = 0
    if raw_root is not None:
        raw_resolved = Path(raw_root).expanduser().resolve()
        if raw_resolved.exists() and not raw_resolved.is_dir():
            violations.append("target_raw_root_not_directory")
        elif raw_resolved.is_dir():
            for root, _dirs, files in os.walk(raw_resolved, followlinks=False):
                for name in files:
                    path = Path(root) / name
                    if path.is_symlink():
                        continue
                    try:
                        raw_bytes += int(path.stat().st_size)
                        raw_file_count += 1
                    except OSError:
                        violations.append("target_raw_retention_stat_failed")
            if raw_bytes > MAX_TARGET_RESEARCH_RAW_BYTES:
                violations.append("target_aggregate_raw_bytes_exceeded")
            if raw_file_count > MAX_TARGET_RESEARCH_RAW_FILES:
                violations.append("target_raw_file_count_exceeded")

    free_bytes = _filesystem_free_bytes(resolved.parent if resolved.name != ":memory:" else Path.cwd())
    if free_bytes < MIN_TARGET_FREE_BYTES:
        violations.append("target_database_min_free_space_guard")
    try:
        process_rss_bytes = _process_rss_bytes()
        memory_probe_available = True
    except ResourceBoundError:
        process_rss_bytes = None
        memory_probe_available = False
        violations.append("target_process_memory_probe_unavailable")
    if process_rss_bytes is not None and process_rss_bytes > MAX_TARGET_PROCESS_RSS_BYTES:
        violations.append("target_process_memory_budget_exceeded")
    return {
        "state": "within_budget" if not violations else "over_budget",
        "ok": not violations,
        "violations": sorted(set(violations)),
        "database_path": str(resolved),
        "database_bytes": db_bytes,
        "database_live_bytes": db_live_bytes,
        "database_free_page_bytes": db_free_page_bytes,
        "wal_bytes": wal_bytes,
        "shm_bytes": shm_bytes,
        "raw_root": str(raw_resolved) if raw_resolved is not None else None,
        "raw_bytes": raw_bytes,
        "raw_file_count": raw_file_count,
        "free_bytes": free_bytes,
        "process_rss_bytes": process_rss_bytes,
        "memory_probe_available": memory_probe_available,
        "limits": {
            "max_database_bytes": MAX_TARGET_DB_BYTES,
            "max_wal_bytes": MAX_TARGET_WAL_BYTES,
            "max_research_raw_bytes": MAX_TARGET_RESEARCH_RAW_BYTES,
            "max_research_raw_files": MAX_TARGET_RESEARCH_RAW_FILES,
            "min_free_bytes": MIN_TARGET_FREE_BYTES,
            "max_process_rss_bytes": MAX_TARGET_PROCESS_RSS_BYTES,
        },
    }


# SQLite releases before 3.51.3 carry the WAL-reset bug: a checkpoint that
# runs while another connection's commit resets the WAL can skip part of a
# transaction (sqlite.org/wal.html#walresetbug).  The SSOT hit it on
# 2026-11-07 16:18Z -- page 1's last frame was lost, the header page count
# fell 1,127 pages short and later writers allocated pages twice -- under
# the python.org 3.13.3 build's bundled 3.49.1.  The project .venv now loads
# a rebuilt _sqlite3 (scripts/sqlite_override/install.sh); a process that
# still has an older library must not open the target at all.
MIN_SAFE_SQLITE_VERSION = (3, 51, 3)


def assert_sqlite_library_safe() -> None:
    if tuple(sqlite3.sqlite_version_info) < MIN_SAFE_SQLITE_VERSION:
        raise ResourceBoundError(
            f"target_sqlite_library_unsafe:{sqlite3.sqlite_version}"
        )


def assert_connection_target_capacity(
    conn: sqlite3.Connection,
    *,
    recover_oversized_wal: bool = False,
) -> Path | None:
    """Apply target guards; WAL recovery requires an explicit writer context."""

    path = _database_path_from_connection(conn)
    if path is None:
        return None
    assert_sqlite_library_safe()
    if recover_oversized_wal:
        checkpoint_target_wal_once_if_oversized(
            conn,
            limit=MAX_TARGET_WAL_BYTES,
        )
    page_size = int(conn.execute("PRAGMA page_size").fetchone()[0] or 4096)
    free_pages = int(conn.execute("PRAGMA freelist_count").fetchone()[0] or 0)
    resolved = assert_target_db_capacity(
        path,
        free_page_bytes=free_pages * page_size,
    )
    max_pages = max(1, MAX_TARGET_DB_BYTES // page_size)
    conn.execute(f"PRAGMA max_page_count={max_pages}")
    conn.execute("PRAGMA wal_autocheckpoint=1000")
    # Autocheckpointing reuses WAL space but never shrinks the file, so a
    # single starved stretch leaves its high-water mark on disk forever --
    # the 2026-08-24 reader leak left a 417MB file that every later reader
    # and writer kept paying to map.  With a size limit the first completed
    # checkpoint truncates the file back under it.
    conn.execute("PRAGMA journal_size_limit=67108864")
    return resolved


__all__ = [
    "VERIFIED_FILE_CACHE_ENTRIES",
    "file_identity",
    "load_verified_file_cached",
    "MAX_INPUT_FILES_PER_BATCH",
    "MAX_JSON_DEPTH",
    "MAX_JSON_INPUT_BYTES",
    "MAX_JSON_NODES",
    "MAX_JSON_OUTPUT_BYTES",
    "MAX_TARGET_DB_BYTES",
    "MAX_TARGET_PROCESS_RSS_BYTES",
    "MAX_TARGET_RESEARCH_RAW_BYTES",
    "MAX_TARGET_RESEARCH_RAW_FILES",
    "MAX_TARGET_WAL_BYTES",
    "MIN_TARGET_FREE_BYTES",
    "MAX_WS_EVIDENCE_CACHE_ROW_BYTES",
    "MAX_WS_EVIDENCE_CACHE_SCOPES",
    "ResourceBoundError",
    "assert_process_memory_budget",
    "assert_sqlite_library_safe",
    "checkpoint_target_wal_once_if_oversized",
    "MIN_SAFE_SQLITE_VERSION",
    "install_wal_yield",
    "READER_YIELD_WAL_BYTES",
    "assert_connection_target_capacity",
    "assert_target_db_capacity",
    "assert_target_raw_retention_budget",
    "bounded_json_bytes",
    "inspect_target_resource_budget",
    "load_bounded_json",
    "write_bounded_json",
]
