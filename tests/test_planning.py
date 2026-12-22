"""El plan semanal: qué se propone, qué se deja descansar y qué datos recibe Claude."""

import json
from datetime import timedelta

from tests.helpers import PLAN, PNPM, SITE_URL, AppCase, FakeSuggest
from vca.http import HttpError
from vca.llm import LLMError
from vca.suggest import Suggestion
from vca.util import same_topic


def idea(keyword, slug="", title="", **fields):
    return {"kind": "new", "slug": slug or keyword.replace(" ", "-"), "title": title or keyword.capitalize(), "category": "Negocio",
            "target_keyword": keyword, "intent": "informational", "angle": "a", "outline": ["b"], "rationale": "c", **fields}


class PlanCase(AppCase):
    def plan(self, *proposals):
        """Hace un plan con esas propuestas de Claude y devuelve los títulos de las que quedan guardadas."""
        self.llm.plan = {"proposals": list(proposals)}
        known = {p["id"] for p in self.db.proposals()}
        self.do("plan")
        return [p["title"] for p in self.db.proposals() if p["id"] not in known]

    def context(self):
        """Lo que recibió Claude en el último plan."""
        return json.loads(next(prompt for task, prompt in reversed(self.llm.calls) if task in ("plan", "topic")))

    def reasons(self):
        return [json.loads(e["detail"])["reason"] for e in self.db.query("SELECT detail FROM events WHERE kind = 'skipped'")]


class AnswerTest(PlanCase):
    def test_rubbish_from_claude_is_ignored(self):
        titles = self.plan(None, "texto", {}, idea("sin titulo", title=" "), {"kind": "improve", "title": "x", "slug": "no-existe"},
                           idea("npm", slug=PNPM), idea("copias de seguridad", outline="no es una lista", secondary_keywords=[1, " a  b "]))
        self.assertEqual(titles, ["Copias de seguridad"])
        saved = self.db.proposals()[0]
        self.assertEqual((saved["outline"], saved["keywords"]), ([], ["1", "a b"]))

    def test_fields_are_checked_one_by_one(self):
        self.plan(idea("copias de seguridad murcia", slug="¡Copias de Seguridad!", category="Inventada", intent="rara"))
        saved = self.db.proposals()[0]
        self.assertEqual((saved["slug"], saved["category"], saved["intent"]), ("copias-de-seguridad", "Negocio", "informational"))

    def test_no_more_than_asked(self):
        self.assertEqual(len(self.plan(*[idea(k) for k in ("docker", "nginx", "postgres", "redis")])), 3)

    def test_no_proposals_is_said(self):
        self.assertEqual(self.plan(), [])
        self.assertIn("no tengo ninguna propuesta", self.tg.text())


class RepeatTest(PlanCase):
    def test_same_topic_with_other_words(self):
        for a, b in (("automatizar procesos", "automatización de procesos"), ("pnpm vs npm", "npm o pnpm"),
                     ("dashboards a medida", "dashboard a medida")):
            self.assertTrue(same_topic(a, b), (a, b))
        for a, b in (("software a medida", "software de facturación"), ("copias de seguridad vps", "seguridad en laravel")):
            self.assertFalse(same_topic(a, b), (a, b))

    def test_what_is_already_open_is_not_proposed_again(self):
        self.plan(idea("automatizar procesos"))
        self.press("draft:1")
        self.work()
        self.wait(days=7)
        self.assertEqual(self.plan(idea("automatización de procesos", slug="otro-slug")), [])
        self.assertIn("ya está en marcha (borrador por revisar)", self.reasons()[0])

    def test_declined_topic_rests_before_coming_back(self):
        self.plan(idea("servidores mcp"))
        self.press("reject:1")
        self.wait(days=7)
        self.assertEqual(self.plan(idea("servidor mcp", slug="otro")), [])
        self.assertEqual(self.reasons(), ["te propuse «Servidores mcp» y la descartaste hace 7 días"])
        self.assertEqual(self.context()["no_proponer_todavia"],
                         [{"titulo": "Servidores mcp", "palabra_clave": "servidores mcp", "motivo": "la descartaste"}])
        self.wait(days=21)
        self.assertEqual(self.plan(idea("servidor mcp", slug="otro")), ["Servidor mcp"])

    def test_ignored_topic_rests_too(self):
        self.plan(idea("pnpm vs yarn"))
        self.wait(days=7)
        self.assertEqual(self.plan(idea("yarn o pnpm", slug="otro")), [])
        self.assertIn("no la decidiste", self.reasons()[0])

    def test_published_topic_is_not_proposed_as_new(self):
        self.live()
        self.wait(days=200)
        self.assertEqual(self.plan(idea("software de gestión a medida", slug="otro")), [])
        self.assertIn("ya publicaste", self.reasons()[0])

    def test_article_that_just_changed_is_left_alone(self):
        self.site.data.posts[0]["date"] = "2026-10-26"
        improve = PLAN["proposals"][1]
        self.assertEqual(self.plan(improve), [])
        self.assertEqual(self.reasons(), ["el artículo cambió hace 7 días: aún no se sabe si ha funcionado"])
        article = next(a for a in self.context()["articulos"] if a["slug"] == PNPM)
        self.assertIn("hace 7 días", article["no_mejorar_todavia"])
        self.wait(days=21)
        self.assertEqual(self.plan(improve), ["Mejorar npm o pnpm"])


    def test_article_that_a_rewrite_would_break_is_left_alone(self):
        self.site.main[PNPM].unsupported = ["[^1]", "<sup>"]
        self.assertEqual(self.plan(PLAN["proposals"][1]), [])
        reason = "el artículo usa [^1], <sup> y al reescribirlo se rompería"
        self.assertEqual(self.reasons(), [reason])
        self.assertEqual([a.get("no_mejorar_todavia") for a in self.context()["articulos"]], [reason, None])


class ExpiryTest(PlanCase):
    def test_undecided_proposals_expire_with_the_next_plan_and_can_be_rescued(self):
        self.plan(idea("copias de seguridad"))
        self.wait(days=7)
        self.plan(idea("monitorizar un vps"))
        self.assertEqual(self.status(1), "expired")
        self.assertIn("Caducan sin respuesta: «Copias de seguridad»", self.tg.text())
        self.press("draft:1")
        self.work()
        self.assertEqual(self.status(1), "review")

    def test_a_plan_that_fails_does_not_expire_anything(self):
        self.plan(idea("copias de seguridad"))
        self.wait(days=7)
        self.llm.fail("plan", LLMError("no ha devuelto JSON"))
        self.do("plan")
        self.assertEqual(self.status(1), "proposed")

    def test_repeating_the_plan_the_same_day_keeps_the_first_one(self):
        self.plan(idea("copias de seguridad"))
        self.plan(idea("monitorizar un vps"))
        self.assertEqual([p["status"] for p in self.db.proposals()], ["proposed", "proposed"])


class SignalsTest(PlanCase):
    def test_summary_counts_pages_not_queries(self):
        """Google oculta parte de las consultas: los totales salen de las páginas."""
        self.gsc.pages = [{"page": f"{SITE_URL}/", "clicks": 10, "impressions": 1500, "position": 4.0},
                          {"page": f"{SITE_URL}/blog/{PNPM}", "clicks": 1, "impressions": 500, "position": 8.0}]
        self.plan()
        self.assertIn("90 días: 2.000 impresiones y 11 clics", self.tg.text())

    def test_index_state_is_reported_and_given_to_claude(self):
        self.gsc.status[f"/blog/{PNPM}"] = {"verdict": "NEUTRAL", "coverage": "Descubierta: sin indexar", "last_crawl": ""}
        self.plan()
        self.assertIn(f"Google tiene indexados 1 de 2 artículos. Fuera: {PNPM}.", self.tg.text())
        states = {a["slug"]: a["google"] for a in self.context()["articulos"]}
        self.assertEqual(states, {PNPM: "Descubierta: sin indexar", "laravel-queues-horizon-produccion": "indexado"})

    def test_inspection_quota_is_respected(self):
        self.gsc.status[f"/blog/{PNPM}"] = {"verdict": "NEUTRAL", "coverage": "x", "last_crawl": ""}
        self.plan()
        self.assertEqual(len(self.gsc.inspected), 2)
        self.wait(days=7)
        self.plan()
        self.assertEqual(self.gsc.inspected[2:], [f"{SITE_URL}/blog/{PNPM}"])  # lo indexado, de mes en mes
        self.wait(days=28)
        self.gsc.fail("inspect", HttpError(429, "Quota exceeded", "https://searchconsole.googleapis.com"))
        self.plan(idea("copias de seguridad"))
        self.assertEqual(self.db.proposals()[-1]["title"], "Copias de seguridad")

    def test_falling_and_competing_pages_reach_claude(self):
        end = (self.clock - timedelta(days=2)).date()

        def query(start, stop, dimensions, row_limit=0, filters=None):
            if list(dimensions) != ["page"]:
                return [{"query": "npm o pnpm", "page": f"{SITE_URL}/blog/{slug}", "clicks": 0, "impressions": 60, "position": 9.0}
                        for slug in (PNPM, "laravel-queues-horizon-produccion")]
            return [{"page": f"{SITE_URL}/blog/{PNPM}", "clicks": 0, "position": 8.0,
                     "impressions": 100 if stop == end - timedelta(days=28) else 40}]

        self.gsc.query = query
        self.plan()
        self.assertIn(f"En caída: {PNPM} (100 → 40 impr. en 28 días)", self.tg.text())
        article = next(a for a in self.context()["articulos"] if a["slug"] == PNPM)
        self.assertEqual(article["cae"], "de 100 a 40 impresiones en 28 días")
        self.assertEqual([r["consulta"] for r in self.context()["articulos_que_compiten_por_la_misma_busqueda"]], ["npm o pnpm"])

    def test_a_retry_does_not_ask_google_again(self):
        self.llm.fail("plan", LLMError("saturado", transient=True))
        self.do("plan")
        self.wait(minutes=5)
        self.work()
        self.assertEqual((self.llm.tasks(), FakeSuggest.runs), (["plan", "plan"], 1))
        self.assertEqual(self.tg.text().count("Empiezo la investigación"), 1)


class LocalAreasTest(PlanCase):
    ENV = {"VCA_LOCAL_AREAS": "Murcia, Cartagena"}

    def test_areas_are_searched_scored_and_explained(self):
        FakeSuggest.found = {k: Suggestion(k, hits=2, best_rank=1) for k in ("webs murcia", "webs cambrils")}
        self.plan()
        self.assertEqual(FakeSuggest.suffixes, ("Murcia",))
        intents = {c["keyword"]: c["intencion"] for c in self.context()["candidatas"]}
        self.assertEqual((intents["webs murcia"], intents["webs cambrils"]), ("local", "informational"))
        self.assertEqual(self.context()["zonas_en_las_que_trabaja_el_autor"], ["Murcia", "Cartagena"])


class TopicTest(PlanCase):
    def test_your_topic_becomes_a_proposal(self):
        self.llm.topic = {"proposals": [idea("copias de seguridad vps", title="Copias en un VPS"), idea("otra")]}
        self.say("/tema copias de seguridad en un VPS")
        self.work()
        self.assertEqual([p["title"] for p in self.db.proposals()], ["Copias en un VPS"])
        self.assertEqual(self.context()["tema_pedido"], "copias de seguridad en un VPS")
        self.assertIn("draft:1", self.tg.buttons())

    def test_a_repeated_topic_is_accepted_with_a_warning(self):
        self.plan(idea("servidores mcp"))
        self.press("reject:1")
        self.llm.topic = {"proposals": [idea("servidor mcp", slug="otro")]}
        self.say("/tema servidores MCP otra vez")
        self.work()
        self.assertEqual(self.status(2), "proposed")
        self.assertIn("⚠️ te propuse «Servidores mcp» y la descartaste hoy", self.tg.text())

    def test_an_idea_claude_does_not_understand(self):
        self.llm.topic = {"proposals": []}
        self.say("/tema eh")
        self.work()
        self.assertIn("Prueba a contármela con otras palabras", self.tg.text())

    def test_the_question_can_be_answered_later(self):
        self.say("/tema")
        self.assertIn("¿Sobre qué quieres escribir?", self.tg.text())
        self.say("Docker para quien empieza")
        self.work()
        self.assertEqual(self.context()["tema_pedido"], "Docker para quien empieza")


class KeywordTest(PlanCase):
    def test_accents_do_not_hide_the_data(self):
        self.plan()
        found = self.app.find_keyword("Software de gestión a medida")
        self.assertEqual(found["impressions"], 140)
        self.assertIsNone(self.app.find_keyword("no existe"))
