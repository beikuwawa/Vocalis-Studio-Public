"""Stage 4B: a probe report plus an environment declaration must become a file section 6.1 accepts.

The important case is the round trip: rank() writes an order, source_selection.load() reads it back
through the frozen contract, and the downloaders must then try exactly that order over exactly that
channel. Anything the reader would discard is a bug here, not a warning there — the reader is not
allowed to change, so the writer is the side that has to be right.

Also pinned: a declaration reorders candidates, never deletes one (section 5.1's fallback), and the
20 % tolerance that keeps noise from rewriting the order on every run.
"""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from voicepack_backend import source_ranking, source_selection

NOW = datetime(2026, 10, 12, 12, 0, 0, tzinfo=timezone.utc)
FAST = "https://hf-mirror.com/repo"
SLOW = "https://huggingface.co/repo"
FILE = "weights/model.ckpt"


def row(url, channel, reachable=True, size=65536, seconds=1.0, status=206, error=None, probe=None):
    """One probe result for one candidate.

    ``url`` is the identity entry the selection file keys on; ``probe`` is the address actually
    asked, which the production registry builds by appending a path (hf families) or an extension
    (NLTK). Defaulting probe to url + path keeps the fixtures shaped like the hf sets.
    """
    return {"url": url if probe is None else probe, "channel": channel, "reachable": reachable,
            "answered": True, "status": status, "range_ok": reachable,
            "bytes": size if reachable else 0, "seconds": seconds, "error": error}


def record(name, identity, results, kind="file", file=FILE):
    return {"set": name, "kind": kind, "file": file, "registered_size": 65536,
            "sites": "test fixture", "identity": list(identity),
            "fingerprint": source_selection.set_fingerprint(identity), "results": results}


def report(sets, channels=("direct", "proxy")):
    return {"schema_version": 1, "generated_at": NOW.isoformat(), "declared_environment": "both",
            "limits": {"byte_cap": 65536, "socket_timeout": 5.0, "item_deadline": 8.0,
                       "channels": list(channels)},
            "sets": sets, "summary": {"items": sum(len(s["results"]) for s in sets)}}


def pair_direct_first(fast_url=FAST, slow_url=SLOW):
    """The usual shape on this machine: one mirror answers fast, the origin answers slowly."""
    return [row(fast_url, "direct", seconds=0.5), row(fast_url, "proxy", seconds=0.6),
            row(slow_url, "direct", seconds=3.0), row(slow_url, "proxy", seconds=4.0)]


class RankingTests(unittest.TestCase):
    def rank(self, sets, declaration="both", channels=("direct", "proxy")):
        return source_ranking.rank(report(sets, channels), declaration)[0]

    def test_the_faster_candidate_is_tried_first(self):
        ranked = self.rank([record("hf-whisper", [SLOW, FAST], pair_direct_first())])[0]
        self.assertEqual(ranked["order"], [FAST, SLOW])
        self.assertEqual(ranked["channels"][FAST], "direct")
        # rows 每个身份占 VALID_CHANNELS 三行（direct/proxy/pac，pac 未探测时也在）：
        # rows[0] 是 FAST 的 direct 行，rows[3] 是 SLOW 的 direct 行。
        self.assertLess(ranked["rows"][0]["rank"], ranked["rows"][3]["rank"])

    def test_a_faster_proxy_candidate_still_waits_behind_a_direct_one_when_direct_is_declared(self):
        # The discriminating case for section 5.1: without channel grouping the arithmetic alone
        # would put the 655 KB/s proxy answer first, and the declaration would have said nothing
        # about priority. It must rank behind the 131 KB/s candidate that answers directly.
        direct_entry = "https://hf-mirror.com/repo"
        proxy_entry = "https://mirror.test/repo"
        sets = [record("hf-whisper", [direct_entry, proxy_entry], [
            row(direct_entry, "direct", seconds=0.5), row(direct_entry, "proxy", seconds=9.0),
            row(proxy_entry, "direct", reachable=False, status=None, seconds=5.0, error="timeout"),
            row(proxy_entry, "proxy", seconds=0.1)])]
        self.assertEqual(self.rank(sets, "direct")[0]["order"], [direct_entry, proxy_entry])
        # Same numbers under "both": nothing is holding the faster one back, so it leads.
        self.assertEqual(self.rank(sets, "both")[0]["order"], [proxy_entry, direct_entry])
        # And under "proxy" the grouping flips the other way.
        self.assertEqual(self.rank(sets, "proxy")[0]["order"], [proxy_entry, direct_entry])

    def test_an_already_fast_origin_stays_first(self):
        ranked = self.rank([record("hf-whisper", [FAST, SLOW], [
            row(FAST, "direct", seconds=0.2), row(FAST, "proxy", seconds=0.2),
            row(SLOW, "direct", seconds=5.0), row(SLOW, "proxy", seconds=5.0)])])[0]
        self.assertEqual(ranked["order"], [FAST, SLOW])

    def test_the_declaration_prefers_its_channel_without_deleting_the_other(self):
        # Origin answers only through the proxy; declared direct, the mirror still wins on direct,
        # and the proxy-only candidate keeps its place at the end instead of vanishing.
        sets = [record("hf-whisper", [FAST, SLOW], [
            row(FAST, "direct", seconds=0.4), row(FAST, "proxy", seconds=0.4),
            row(SLOW, "direct", reachable=False, seconds=5.0, status=None, error="timed out"),
            row(SLOW, "proxy", seconds=1.0)])]
        direct = self.rank(sets, "direct")[0]
        self.assertEqual(direct["order"], [FAST, SLOW])
        self.assertEqual(direct["channels"][SLOW], "proxy")
        both = self.rank(sets, "both")[0]
        self.assertEqual(both["order"], [FAST, SLOW])

    def test_declaring_proxy_puts_the_proxy_candidate_in_front(self):
        sets = [record("hf-whisper", [FAST, SLOW], [
            row(FAST, "direct", seconds=0.9), row(FAST, "proxy", seconds=3.0),
            row(SLOW, "direct", seconds=6.0, reachable=False, status=None, error="x"),
            row(SLOW, "proxy", seconds=1.0)])]
        self.assertEqual(self.rank(sets, "proxy")[0]["order"], [SLOW, FAST])
        self.assertEqual(self.rank(sets, "both")[0]["order"], [FAST, SLOW])

    def test_a_candidate_the_probe_never_asked_stays_at_the_end(self):
        # A single-channel report: the other channel was never asked, so its rows are shown as
        # untested rather than absent, and the built-in order stands as the fallback. rows keep
        # one slot per VALID_CHANNELS entry (direct/proxy/pac), pac included even when absent —
        # "not probed" is a statement about the channel, not a deletion.
        sets = [record("hf-whisper", [FAST, SLOW], [row(FAST, "direct", seconds=0.5),
                                                    row(SLOW, "direct", seconds=0.9)])]
        ranked = self.rank(sets, "direct", channels=("direct",))[0]
        self.assertEqual(ranked["measured_channels"], ["direct"])
        self.assertEqual(ranked["untested_channels"], ["proxy", "pac"])
        self.assertEqual([item["channel"] for item in ranked["rows"]],
                         ["direct", "proxy", "pac", "direct", "proxy", "pac"])
        self.assertEqual([item["probed"] for item in ranked["rows"]],
                         [True, False, False, True, False, False])
        self.assertEqual(ranked["order"], [FAST, SLOW])

    def test_unreachable_and_unprobed_candidates_sort_by_their_original_position(self):
        third = "https://example.test/other/repo"
        sets = [record("group", [SLOW, FAST, third], [
            row(SLOW, "direct", reachable=False, seconds=5.0, status=None, error="timeout"),
            row(third, "direct", reachable=False, seconds=5.0, status=None, error="timeout"),
            row(FAST, "direct", seconds=0.5)])]
        ranked = self.rank(sets, "direct")[0]
        self.assertEqual(ranked["order"], [FAST, SLOW, third])

    def test_a_small_difference_keeps_the_previous_order(self):
        sets = [record("hf-whisper", [SLOW, FAST], [
            row(SLOW, "direct", seconds=1.0, size=65536), row(SLOW, "proxy", seconds=1.0, size=65536),
            row(FAST, "direct", seconds=0.92, size=65536),
            row(FAST, "proxy", seconds=0.92, size=65536)])]
        ranked = self.rank(sets, "both")[0]
        self.assertEqual(ranked["order"], [SLOW, FAST])

    def test_a_large_difference_reorders(self):
        sets = [record("hf-whisper", [SLOW, FAST], [
            row(SLOW, "direct", seconds=3.0), row(SLOW, "proxy", seconds=3.0),
            row(FAST, "direct", seconds=0.3), row(FAST, "proxy", seconds=0.3)])]
        self.assertEqual(self.rank(sets, "both")[0]["order"], [FAST, SLOW])

    def test_a_stale_fingerprint_is_refused_rather_than_written(self):
        broken = record("hf-whisper", [SLOW, FAST], pair_direct_first())
        broken["fingerprint"] = "0" * 64
        ranked, warnings = source_ranking.rank(report([broken]))
        self.assertEqual(ranked, [])
        self.assertIn("identity 与指纹不一致", warnings[0])

    def test_rows_carry_the_channel_and_the_measured_rate(self):
        ranked = self.rank([record("hf-whisper", [SLOW, FAST], pair_direct_first())])[0]
        mirror = [item for item in ranked["rows"] if item["identity"] == FAST]
        self.assertEqual(len(mirror), 3)
        self.assertEqual({item["channel"] for item in mirror}, {"direct", "proxy", "pac"})
        self.assertAlmostEqual(mirror[0]["rate"], 65536 / 0.5, places=3)
        self.assertTrue(any(item["preferred"] for item in mirror))

    def test_an_unknown_declaration_is_a_caller_mistake(self):
        with self.assertRaises(ValueError):
            source_ranking.rank(report([]), "watt-toolkit")

    def test_the_nltk_base_to_request_url_mapping_survives_the_suffix(self):
        # NLTK identities are the CANDIDATES bases; the probed URL is the base plus ".zip". The
        # writer must key the selection file on the base, or the reader's fingerprint never matches.
        base_a, base_b = "https://a.test/nltk_data/ttk/averaged_perceptron_tagger_eng", \
            "https://b.test/ttk/averaged_perceptron_tagger_eng"
        sets = [record("nltk", [base_a, base_b], [
            row(base_b, "direct", seconds=0.2, size=1024, probe=base_b + ".zip"),
            row(base_a, "direct", seconds=1.0, size=1024, probe=base_a + ".zip")],
            file="averaged_perceptron_tagger_eng.zip")]
        ranked = self.rank(sets, "direct")[0]
        self.assertEqual(ranked["order"], [base_b, base_a])
        self.assertEqual(ranked["channels"][base_b], "direct")

    def test_the_hf_family_keys_on_the_base_not_the_probed_file(self):
        # Same trap, other family: the probe asks for a whole weight file, the identity is the two
        # repository bases. Ranking the request URL would write a fingerprint nobody reads.
        sets = [record("hf-gsv-models", [SLOW, FAST], [
            row(SLOW, "direct", seconds=4.0, probe=SLOW + "/" + FILE),
            row(FAST, "direct", seconds=0.6, probe=FAST + "/" + FILE)],
            file=FILE)]
        ranked = self.rank(sets, "direct")[0]
        self.assertEqual(ranked["order"], [FAST, SLOW])
        self.assertEqual(ranked["fingerprint"], source_selection.set_fingerprint([SLOW, FAST]))
        self.assertEqual([item["url"] for item in ranked["rows"] if item["probed"]],
                         [FAST + "/" + FILE, SLOW + "/" + FILE])
        # 未探测的行按身份每个通道占一行（这里只测了 direct，proxy 与 pac 各两行未探测）。
        self.assertEqual([item["identity"] for item in ranked["rows"] if not item["probed"]],
                         [FAST, FAST, SLOW, SLOW])


class PacChannelTests(unittest.TestCase):
    """pac 是发现式通道：参与测量与排序，但不进声明——声明只改 direct/proxy 的优先级。"""

    def rank(self, sets, declaration="both", channels=("direct", "proxy", "pac")):
        return source_ranking.rank(report(sets, channels), declaration)[0]

    def test_a_pac_row_is_measured_and_can_win_the_transport(self):
        # 只有 pac 可达时它就是首选通道——即使声明是 direct（声明改优先级，不改候选命运）。
        sets = [record("hf", [FAST, SLOW], [
            row(FAST, "direct", reachable=False, error="refused"),
            row(FAST, "proxy", reachable=False, error="refused"),
            row(FAST, "pac", seconds=0.8),
            row(SLOW, "direct", reachable=False, error="refused"),
            row(SLOW, "proxy", reachable=False, error="refused"),
            row(SLOW, "pac", seconds=2.0),
        ])]
        entry = self.rank(sets, declaration="direct")[0]
        self.assertEqual(entry["measured_channels"], ["direct", "proxy", "pac"])
        self.assertEqual(entry["channels"], {FAST: "pac", SLOW: "pac"})
        by_channel = {(r["identity"], r["channel"]): r for r in entry["rows"]}
        self.assertTrue(by_channel[(FAST, "pac")]["reachable"])
        self.assertTrue(by_channel[(FAST, "pac")]["preferred"])
        # 探过但死了，与「从未探测」是两句话：direct 行 probed=True、reachable=False。
        self.assertTrue(by_channel[(FAST, "direct")]["probed"])
        self.assertFalse(by_channel[(FAST, "direct")]["reachable"])

    def test_an_unprobed_pac_channel_is_listed_as_untested_not_dead(self):
        sets = [record("hf", [FAST, SLOW], pair_direct_first())]
        entry = self.rank(sets, channels=("direct", "proxy"))[0]
        self.assertEqual(entry["untested_channels"], ["pac"])
        pac_rows = [r for r in entry["rows"] if r["channel"] == "pac"]
        self.assertTrue(pac_rows)
        self.assertTrue(all(not r["probed"] and not r["reachable"] for r in pac_rows))

    def test_the_document_may_pin_pac_and_the_reader_still_accepts_it(self):
        sets = [record("hf", [FAST, SLOW], [
            row(FAST, "direct", reachable=False, error="refused"),
            row(FAST, "proxy", reachable=False, error="refused"),
            row(FAST, "pac", seconds=0.8),
            row(SLOW, "direct", seconds=2.0),
            row(SLOW, "proxy", seconds=2.5),
            row(SLOW, "pac", seconds=2.0),
        ])]
        entry = self.rank(sets)[0]
        entry["order"] = [FAST, SLOW]
        entry["channels"] = {FAST: "pac"}
        document, warnings = source_ranking.selection_document([entry], now=NOW)
        self.assertEqual(warnings, [])
        section = document["selections"][source_selection.set_fingerprint([FAST, SLOW])]
        self.assertEqual(section["channels"], {FAST: "pac"})


class DocumentTests(unittest.TestCase):
    def document(self, sets, declaration="both"):
        ranked, _warnings = source_ranking.rank(report(sets, channels=("direct", "proxy")),
                                                declaration)
        return source_ranking.selection_document(ranked, NOW)

    def test_the_document_follows_the_frozen_contract(self):
        doc, warned = self.document([record("hf-whisper", [SLOW, FAST], pair_direct_first())])
        self.assertEqual(warned, [])
        self.assertEqual(doc["schema_version"], source_selection.SCHEMA_VERSION)
        self.assertEqual(doc["created_at"], NOW.isoformat())
        key = source_selection.set_fingerprint([SLOW, FAST])
        self.assertEqual(list(doc["selections"]), [key])
        self.assertEqual(doc["selections"][key]["order"], [FAST, SLOW])
        self.assertEqual(doc["selections"][key]["channels"], {FAST: "direct", SLOW: "direct"})

    def test_a_set_that_would_change_nothing_is_left_out(self):
        # Nothing answered on any channel: the built-in order stands and no channel is claimed, so
        # writing this set would add a条目 the reader treats as a no-op.
        sets = [record("hf-whisper", [FAST, SLOW], [
            row(FAST, "direct", reachable=False, status=None, seconds=5.0, error="timeout"),
            row(FAST, "proxy", reachable=False, status=None, seconds=5.0, error="timeout"),
            row(SLOW, "direct", reachable=False, status=None, seconds=5.0, error="timeout"),
            row(SLOW, "proxy", reachable=False, status=None, seconds=5.0, error="timeout")])]
        doc, _warnings = self.document(sets, "both")
        self.assertEqual(doc["selections"], {})

    def test_an_unchanged_order_is_still_written_when_a_channel_was_chosen(self):
        # Order and transport are two separate questions (section 6.3): keeping the built-in order
        # but pinning the carrier is a real decision and must survive into the file.
        sets = [record("hf-whisper", [FAST, SLOW], [
            row(FAST, "direct", seconds=0.5), row(FAST, "proxy", seconds=4.0),
            row(SLOW, "direct", seconds=0.6), row(SLOW, "proxy", seconds=4.0)])]
        doc, _warnings = self.document(sets, "both")
        entry = list(doc["selections"].values())[0]
        self.assertEqual(entry["order"], [FAST, SLOW])
        self.assertEqual(entry["channels"], {FAST: "direct", SLOW: "direct"})

    def test_the_reader_round_trips_the_written_order(self):
        # The contract is what the downloaders consume, so the writer is tested through it: load the
        # document exactly as --use-probe would and ask the two questions the downloaders ask.
        doc, warned = self.document([record("hf-whisper", [SLOW, FAST], pair_direct_first())])
        self.assertEqual(warned, [])
        with tempfile.TemporaryDirectory(prefix="ranking_round_") as name:
            path = Path(name) / "source_selection.json"
            path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            messages = []
            selection = source_selection.load(path, now=NOW, warn=messages.append)
        self.assertEqual(messages, [], "the reader must accept what the writer produced")
        identity = [SLOW, FAST]
        self.assertEqual(selection.order_for(identity), [FAST, SLOW])
        self.assertEqual(selection.channel_for(FAST + "/" + FILE), "direct")
        self.assertEqual(selection.unmatched({source_selection.set_fingerprint(identity)}), [])

    def test_an_edited_order_still_validates_against_the_identity(self):
        ranked = [{
            "set": "hf-whisper", "fingerprint": source_selection.set_fingerprint([SLOW, FAST]),
            "identity": [SLOW, FAST], "order": [SLOW, FAST],
            "channels": {FAST: "proxy"},
        }]
        doc, warned = source_ranking.selection_document(ranked, NOW)
        self.assertEqual(warned, [])
        self.assertEqual(list(doc["selections"].values())[0]["order"], [SLOW, FAST])

    def test_a_non_permutation_is_refused_before_it_is_written(self):
        ranked = [{"set": "x", "fingerprint": source_selection.set_fingerprint([SLOW, FAST]),
                   "identity": [SLOW, FAST], "order": [FAST, FAST], "channels": {}}]
        doc, warned = source_ranking.selection_document(ranked, NOW)
        self.assertEqual(doc["selections"], {})
        self.assertIn("不是 identity 的排列", warned[0])

    def test_a_bad_channel_value_drops_only_that_item(self):
        fingerprint = source_selection.set_fingerprint([SLOW, FAST])
        ranked = [{"set": "x", "fingerprint": fingerprint, "identity": [SLOW, FAST],
                   "order": [FAST, SLOW], "channels": {FAST: "vpn", SLOW: "direct"}}]
        doc, warned = source_ranking.selection_document(ranked, NOW)
        entry = doc["selections"][fingerprint]
        self.assertEqual(entry["order"], [FAST, SLOW])
        self.assertEqual(entry["channels"], {SLOW: "direct"})
        self.assertIn("通道值", warned[0])

    def test_a_channel_key_outside_the_order_is_dropped(self):
        fingerprint = source_selection.set_fingerprint([SLOW, FAST])
        ranked = [{"set": "x", "fingerprint": fingerprint, "identity": [SLOW, FAST],
                   "order": [FAST, SLOW], "channels": {"https://elsewhere.test/a": "direct"}}]
        doc, warned = source_ranking.selection_document(ranked, NOW)
        self.assertEqual(doc["selections"][fingerprint]["channels"], {})
        self.assertIn("不在候选里", warned[0])

    def test_a_fingerprint_that_does_not_match_its_identity_is_not_written(self):
        ranked = [{"set": "x", "fingerprint": "f" * 64, "identity": [SLOW, FAST],
                   "order": [FAST, SLOW], "channels": {}}]
        doc, warned = source_ranking.selection_document(ranked, NOW)
        self.assertEqual(doc["selections"], {})
        self.assertIn("指纹与候选集合不符", warned[0])

    def test_the_active_selection_then_reorders_a_real_identity(self):
        # End of the chain: what the panel writes is what reorder() applies.
        doc, _warned = self.document([record("hf-whisper", [SLOW, FAST], pair_direct_first())])
        try:
            with tempfile.TemporaryDirectory(prefix="ranking_apply_") as name:
                path = Path(name) / "source_selection.json"
                path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
                source_selection.activate(source_selection.load(path, now=NOW,
                                                                warn=lambda _text: None))
                self.assertEqual(source_selection.reorder([SLOW, FAST]), [FAST, SLOW])
                self.assertEqual(source_selection.active_opener() is not None, True)
            with tempfile.TemporaryDirectory() as other:
                missing = source_selection.load(Path(other) / "absent.json", now=NOW,
                                                warn=lambda _text: None)
            source_selection.activate(missing)
            self.assertEqual(source_selection.reorder([SLOW, FAST]), [SLOW, FAST])
            self.assertIsNone(source_selection.active_opener())
        finally:
            source_selection.deactivate()


class RateNoteTests(unittest.TestCase):
    def test_zero_and_unknown_rates_have_a_placeholder(self):
        self.assertEqual(source_ranking.rate_note(0), "—")
        self.assertEqual(source_ranking.rate_note(float("nan")), "—")

    def test_units_follow_the_magnitude(self):
        self.assertEqual(source_ranking.rate_note(1024 ** 2), "1.0 MB/s")
        self.assertEqual(source_ranking.rate_note(32 * 1024), "32 KB/s")


if __name__ == "__main__":
    unittest.main()
