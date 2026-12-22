"""De las filas de Search Console y el autocompletado a una lista de candidatas con su puntuación."""

import unittest

from tests.helpers import PNPM, SITE_URL, site_data
from vca import learning, research
from vca.http import HttpError
from vca.suggest import Suggest, Suggestion


def row(query, page, clicks=0, impressions=10, position=10.0):
    return {"query": query, "page": SITE_URL + page, "clicks": clicks, "impressions": impressions, "position": position}


class IntentTest(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(research.classify_intent("software a medida para empresas"), "commercial")
        self.assertEqual(research.classify_intent("npm o pnpm"), "comparison")
        self.assertEqual(research.classify_intent("pnpm vs npm"), "comparison")
        self.assertEqual(research.classify_intent("qué es pnpm"), "informational")

    def test_only_your_own_areas_are_local(self):
        areas = ["Murcia", "Molina de Segura"]
        self.assertEqual(research.classify_intent("aplicaciones moviles murcia", areas), "local")
        self.assertEqual(research.classify_intent("webs en molina de segura", areas), "local")
        self.assertEqual(research.classify_intent("ia for pymes cambrils", areas), "commercial")
        self.assertEqual(research.classify_intent("aplicaciones moviles murcia"), "informational")
        self.assertEqual(research.classify_intent("murciano ilustre", areas), "informational")


class AggregateTest(unittest.TestCase):
    def test_sums_and_weights_position(self):
        cand = research.aggregate_gsc([row("npm o pnpm", f"/blog/{PNPM}", 1, 90, 7.0), row("npm o pnpm", "/blog", 0, 10, 17.0)])["npm o pnpm"]
        self.assertEqual((cand.impressions, cand.clicks, cand.position), (100, 1, 8.0))
        self.assertTrue(cand.page.endswith(PNPM))


class CoverageTest(unittest.TestCase):
    def test_by_the_page_that_ranks(self):
        cand = research.Candidate("diferencia entre npm y pnpm", page=f"{SITE_URL}/blog/{PNPM}#tabla", position=7.0)
        self.assertEqual(research.coverage(cand, site_data()), PNPM)

    def test_by_terms(self):
        self.assertEqual(research.coverage(research.Candidate("laravel horizon produccion"), site_data()),
                         "laravel-queues-horizon-produccion")

    def test_uncovered(self):
        self.assertEqual(research.coverage(research.Candidate("agentes de ia para pymes"), site_data()), "")

    def test_service_match(self):
        self.assertEqual(research.match_service("software de gestión a medida", site_data()), "apps-medida")
        self.assertEqual(research.match_service("receta de paella", site_data()), "")


class CandidatesTest(unittest.TestCase):
    def build(self, rows, suggestions=None, **kwargs):
        return research.build_candidates(rows, suggestions or {}, site_data(), learning.merged_weights({}), {}, **kwargs)

    def test_merges_sources_and_scores(self):
        cands = self.build(
            [row("software de gestion a medida", "/servicios/apps-medida", 0, 140, 64.2)],
            {"software de gestion a medida": Suggestion("software de gestión a medida", hits=3, best_rank=2),
             "pnpm que es": Suggestion("pnpm que es", hits=1, best_rank=5)})
        top = cands[0]
        self.assertEqual((top.impressions, top.suggest_hits, top.service), (140, 3, "apps-medida"))
        self.assertEqual(top.features["demand"], 0.75)
        self.assertGreater(top.score, cands[-1].score)

    def test_pages_that_fall_or_waste_their_position_score_more(self):
        rows = [row("npm o pnpm", f"/blog/{PNPM}", 3, 220, 7.2)]
        plain, falling = self.build(rows)[0], self.build(rows, falling=[f"/blog/{PNPM}"])[0]
        self.assertEqual((plain.features["ctr_gap"], plain.features["falling"]), (1.0, 0.0))
        self.assertEqual(falling.features["falling"], 1.0)
        self.assertGreater(falling.score, plain.score)

    def test_noise_is_dropped(self):
        self.assertEqual(self.build([row("a", "/"), row("de la", "/"), row("x" * 90, "/")]), [])

    def test_seeds_are_unique(self):
        seeds = research.seeds_from(site_data(), {}, ["Agentes IA", "agentes ia"])
        self.assertEqual(len(seeds), len({s.lower() for s in seeds}))
        self.assertIn("agentes ia", seeds)


class SuggestTest(unittest.TestCase):
    def suggest(self, fetch, **kwargs):
        return Suggest(fetch=fetch, sleep=lambda _: None, **kwargs)

    def test_counts_hits_and_rank(self):
        calls = []

        def fetch(query):
            calls.append(query)
            return ["pnpm vs npm", "pnpm install"]

        found = self.suggest(fetch).expand(["pnpm"], extra_suffixes=["murcia"])
        self.assertEqual((found["pnpm vs npm"].hits, found["pnpm vs npm"].best_rank), (len(calls), 1))
        self.assertEqual(found["pnpm install"].best_rank, 2)
        self.assertIn("pnpm murcia", calls)

    def test_respects_the_request_cap(self):
        suggest = self.suggest(lambda q: ["x"], max_requests=3)
        suggest.expand(["a", "b", "c"])
        self.assertEqual(suggest.requests, 3)

    def test_stops_when_google_says_so(self):
        def fetch(query):
            raise HttpError(429, "", "https://suggestqueries.google.com/x")

        suggest = self.suggest(fetch)
        self.assertEqual(suggest.expand(["a", "b"]), {})
        self.assertEqual((suggest.requests, suggest.blocked), (1, True))

    def test_other_failures_only_lose_that_query(self):
        answers = iter([HttpError(500, "", "u"), ValueError("no es JSON"), ["copias de seguridad"]])

        def fetch(query):
            answer = next(answers, [])
            if isinstance(answer, Exception):
                raise answer
            return answer

        self.assertEqual(list(self.suggest(fetch).expand(["copias"])), ["copias de seguridad"])


if __name__ == "__main__":
    unittest.main()
