"""The AI provider (Groq / Claude) for translations and voice entry.

No real call is ever made: ai.ask_json (or the HTTP / SDK layer under it) is
replaced by fakes.
"""

import json
from datetime import date, timedelta
from decimal import Decimal as D
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import ai, translate, voice
from .management.commands.seed_categories import seed
from .models import Account, Category, Profile, TextTranslation, Transaction

User = get_user_model()
GROQ = {"AI_PROVIDER": "groq", "AI_API_KEY": "test-key-not-real", "AI_MODEL": "",
        "TRANSLATE_URL": ""}
NONE = {"AI_PROVIDER": "", "AI_API_KEY": "", "TRANSLATE_URL": ""}


def fake_translate(system, user, schema, max_tokens=0, effort="low"):
    """'[xx] text' for each input; Thai detected for Thai letters, else English."""
    target = "Thai" if "into Thai" in system else "Italian" if "into Italian" in system else "?"
    code = {"Thai": "th", "Italian": "it"}.get(target, "en")
    items = []
    for t in json.loads(user)["texts"]:
        lang = "th" if any("฀" <= ch <= "๿" for ch in t["text"]) else "en"
        # Like the real model: a text already in the target language comes back as it is.
        text = t["text"] if lang == code else f"[{code}] {t['text']}"
        items.append({"i": t["i"], "lang": lang, "text": text})
    return {"items": items}


class SettingsTests(TestCase):
    def test_provider_needs_a_key(self):
        with mock.patch.dict("os.environ", {"AI_PROVIDER": "groq", "AI_API_KEY": ""}):
            self.assertFalse(ai.enabled())
        with mock.patch.dict("os.environ", {"AI_PROVIDER": "other", "AI_API_KEY": "x"}):
            self.assertFalse(ai.enabled())
        with mock.patch.dict("os.environ", GROQ):
            self.assertTrue(ai.enabled())
            self.assertEqual(ai.engine(), "groq:openai/gpt-oss-120b")
        with mock.patch.dict("os.environ", {"AI_PROVIDER": "anthropic", "AI_API_KEY": "x",
                                            "AI_MODEL": ""}):
            self.assertEqual(ai.model(), "claude-haiku-5-5")


@mock.patch.dict("os.environ", GROQ)
class GroqTests(TestCase):
    def answer(self, status, payload):
        resp = mock.Mock(status_code=status, text=json.dumps(payload))
        resp.json.return_value = payload
        return resp

    def test_request_and_answer(self):
        payload = {"choices": [{"finish_reason": "stop",
                                "message": {"content": '{"items": []}'}}]}
        with mock.patch("ledger.ai.requests.post", return_value=self.answer(200, payload)) as post:
            self.assertEqual(ai.ask_json("sys", "hi", {"type": "object"}), {"items": []})
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["model"], "openai/gpt-oss-120b")
        self.assertEqual(body["response_format"]["type"], "json_schema")
        self.assertTrue(body["response_format"]["json_schema"]["strict"])
        self.assertEqual(body["reasoning_effort"], "low")
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"],
                         "Bearer test-key-not-real")

    def test_rate_limit_and_errors(self):
        with mock.patch("ledger.ai.requests.post", return_value=self.answer(429, {})):
            with self.assertRaises(ai.RateLimited):
                ai.ask_json("s", "u", {})
        with mock.patch("ledger.ai.requests.post", return_value=self.answer(500, {})):
            with self.assertRaises(ai.AIError):
                ai.ask_json("s", "u", {})
        cut = {"choices": [{"finish_reason": "length", "message": {"content": "{"}}]}
        with mock.patch("ledger.ai.requests.post", return_value=self.answer(200, cut)):
            with self.assertRaises(ai.BadAnswer):
                ai.ask_json("s", "u", {})
        # Seen on the Pi: Groq rejects its own answer when it breaks the schema.
        schema = {"error": {"message": "Generated JSON does not match the expected schema.",
                            "code": "json_validate_failed"}}
        with mock.patch("ledger.ai.requests.post", return_value=self.answer(400, schema)):
            with self.assertRaises(ai.BadAnswer):
                ai.ask_json("s", "u", {})
        with mock.patch("ledger.ai.requests.post", return_value=self.answer(400, {})):
            with self.assertRaises(ai.AIError) as other:
                ai.ask_json("s", "u", {})
            self.assertNotIsInstance(other.exception, ai.BadAnswer)


@mock.patch.dict("os.environ", {"AI_PROVIDER": "anthropic", "AI_API_KEY": "x", "AI_MODEL": ""})
class ClaudeTests(TestCase):
    def test_request_and_answer(self):
        block = mock.Mock(type="text", text='{"items": []}')
        response = mock.Mock(stop_reason="end_turn", content=[block])
        with mock.patch("anthropic.Anthropic") as client:
            client.return_value.messages.create.return_value = response
            self.assertEqual(ai.ask_json("sys", "hi", {"type": "object"}), {"items": []})
        kwargs = client.return_value.messages.create.call_args.kwargs
        self.assertEqual(kwargs["model"], "claude-haiku-5-5")
        self.assertEqual(kwargs["output_config"]["format"]["type"], "json_schema")
        self.assertNotIn("temperature", kwargs)

    def test_refusal_is_an_error(self):
        response = mock.Mock(stop_reason="refusal", content=[])
        with mock.patch("anthropic.Anthropic") as client:
            client.return_value.messages.create.return_value = response
            with self.assertRaises(ai.AIError):
                ai.ask_json("s", "u", {})


@mock.patch.dict("os.environ", GROQ)
class AITranslationTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        Profile.objects.filter(user=self.me).update(language="it")
        Profile.objects.filter(user=self.her).update(language="th")
        self.acc = Account.objects.create(name="Joint", currency="THB", owner=self.me,
                                          visibility=Account.SHARED)

    def test_batch_translation_only_for_languages_in_use(self):
        with mock.patch("ledger.ai.ask_json", side_effect=fake_translate) as ask:
            added = translate.ensure_many(["Hobbies – PayPal to Fineco", "ข้าวมันไก่"])
        self.assertEqual(added, 4)                       # 2 texts x (it, th): nobody uses en
        self.assertEqual(ask.call_count, 2)              # one request per language
        self.assertEqual(ask.call_args.kwargs["effort"], "low")              # thinking costs most of the tokens
        self.assertEqual(translate.lookup(["ข้าวมันไก่"], "it"), {"ข้าวมันไก่": "[it] ข้าวมันไก่"})
        self.assertEqual(translate.lookup(["ข้าวมันไก่"], "th"), {})   # same language: original
        row = TextTranslation.objects.filter(target="th").first()
        self.assertEqual(row.engine, "groq:openai/gpt-oss-120b")

    def test_libretranslate_rows_are_made_again(self):
        old = TextTranslation.objects.create(source_hash=translate.text_hash("Car Tax"),
                                             target="th", source_lang="en", text="bad", engine="")
        with mock.patch("ledger.ai.ask_json", side_effect=fake_translate):
            translate.ensure_many(["Car Tax"])
        old.refresh_from_db()
        self.assertEqual(old.text, "[th] Car Tax")
        with mock.patch("ledger.ai.ask_json", side_effect=fake_translate) as ask:
            self.assertEqual(translate.ensure_many(["Car Tax"]), 0)
        ask.assert_not_called()

    def test_glossary_uses_the_app_category_names(self):
        Category.objects.create(name_en="Hobbies", name_it="Hobby", name_th="งานอดิเรก")
        lines = ai._category_glossary(["Hobbies – Hype to PayPal"], "th")
        self.assertEqual(lines, ["Hobbies = งานอดิเรก"])
        Category.objects.create(name_en="Food", name_it="Cibo", name_th="อาหาร")
        self.assertEqual(ai._category_glossary(["Fast Food – KFC"], "it"), [])
        with mock.patch("ledger.ai.ask_json", side_effect=fake_translate) as ask:
            ai.translate_many(["Hobbies – Hype to PayPal"], "th")
        system = ask.call_args.args[0]
        self.assertIn("Hobbies = งานอดิเรก", system)
        self.assertIn("Keep exactly as written", system)

    def test_catch_up_command_stops_at_the_rate_limit(self):
        for n in range(3):
            Transaction.objects.create(account=self.acc, date=date(2026, 11, 1), amount=D("-1"),
                                       original_amount=D("-1"), original_currency="THB",
                                       description=f"text {n}", created_by=self.me)
        out = StringIO()
        with mock.patch("ledger.ai.ask_json",
                        side_effect=ai.RateLimited("slow down", daily=True)):
            call_command("translate_texts", stdout=out)
        self.assertIn("rate limit", out.getvalue())
        with mock.patch("ledger.ai.ask_json", side_effect=fake_translate):
            out = StringIO()
            call_command("translate_texts", stdout=out)
        self.assertIn("6 translations added", out.getvalue())
        with mock.patch("ledger.ai.ask_json", side_effect=fake_translate):
            out = StringIO()
            call_command("translate_texts", stdout=out)
        self.assertIn("Everything is translated", out.getvalue())

    def test_per_minute_limit_waits_and_goes_on(self):
        Transaction.objects.create(account=self.acc, date=date(2026, 11, 1), amount=D("-1"),
                                   original_amount=D("-1"), original_currency="THB",
                                   description="text", created_by=self.me)
        calls = [ai.RateLimited("minute"), fake_translate, fake_translate]

        def ask(*a, **kw):
            step = calls.pop(0)
            if isinstance(step, Exception):
                raise step
            return step(*a, **kw)

        out = StringIO()
        with mock.patch("ledger.ai.ask_json", side_effect=ask),                 mock.patch("ledger.management.commands.translate_texts.time.sleep") as sleep:
            call_command("translate_texts", stdout=out)
        sleep.assert_called_once_with(60)
        self.assertIn("2 translations added", out.getvalue())

    def test_thai_names_are_written_in_latin_letters(self):
        thai = "Payment EDC/K SHOP/MYQR Paid for Ref X9007 ปตท.บางนาปิโตรเลียม"
        latin = "Pagamento EDC/K SHOP/MYQR per Rif X9007 PTT Bang Na Petroleum"
        self.assertFalse(ai.invented_name(thai, latin))                 # PTT is allowed
        self.assertTrue(ai.invented_name(thai, "Pagamento EDC/K SHOP per X9007 PTT"))  # MYQR lost
        seen = {}

        def answer(system, user, schema, max_tokens=0, effort="low"):
            seen[len(seen)] = system
            return {"items": [{"i": 0, "lang": "en", "text": latin}]}

        with mock.patch("ledger.ai.ask_json", side_effect=answer):
            self.assertEqual(ai.translate_many([thai], "it")[0][0], latin)
            ai.translate_many([thai], "th")
        self.assertIn("Thai script never stays", seen[0])               # into Italian
        self.assertNotIn("Thai script never stays", seen[1])            # into Thai

    def test_a_changed_name_is_asked_again_then_left_as_typed(self):
        self.assertTrue(ai.invented_name("Tech gear – ENAC license", "อุปกรณ์ – ENGL ใบอนุญาต"))
        self.assertFalse(ai.invented_name("Car Fuel – STAZIONE AGIP", "น้ำมันรถ – STAZIONE AGIP"))
        self.assertFalse(ai.invented_name("Movement – Fienco to Hype", "โอนเงิน – Fineco ไป Hype"))

        def bad(system, user, schema, max_tokens=0, effort="low"):
            items = json.loads(user)["texts"]
            return {"items": [{"i": t["i"], "lang": "en", "text": "ENGL licenza"} for t in items]}

        with mock.patch("ledger.ai.ask_json", side_effect=bad) as ask:
            translate.ensure_many(["ENAC license"])
        self.assertEqual(ask.call_count, 4)          # batch + retry, for it and th
        row = TextTranslation.objects.get(target="it")
        self.assertEqual(row.text, "ENAC license")    # shown as typed, not asked again
        self.assertEqual(translate.lookup(["ENAC license"], "it"), {})
        with mock.patch("ledger.ai.ask_json", side_effect=bad) as ask:
            translate.ensure_many(["ENAC license"])
        ask.assert_not_called()

    def test_a_badly_shaped_batch_answer_is_asked_again_one_by_one(self):
        texts = ["Car Tax", "Bar – Cocktail SWEET", "Hobbies – Hype to PayPal"]
        state = {"batches": 0}

        def flaky(system, user, schema, max_tokens=0, effort="low"):
            if len(json.loads(user)["texts"]) > 1:
                state["batches"] += 1
                raise ai.BadAnswer("items: expected array, but got object")
            return fake_translate(system, user, schema, max_tokens, effort)

        with mock.patch("ledger.ai.ask_json", side_effect=flaky):
            self.assertEqual(translate.ensure_many(texts), 6)    # 3 texts x (it, th)
        self.assertEqual(state["batches"], 2)                    # one per language
        self.assertEqual(translate.lookup(["Car Tax"], "it"), {"Car Tax": "[it] Car Tax"})

    def test_catch_up_command_goes_on_after_a_bad_answer(self):
        for n in range(2):
            Transaction.objects.create(account=self.acc, date=date(2026, 11, 1), amount=D("-1"),
                                       original_amount=D("-1"), original_currency="THB",
                                       description=f"text {n}", created_by=self.me)
        calls = [ai.BadAnswer("schema")] + [fake_translate] * 10

        def ask(*a, **kw):
            step = calls.pop(0)
            if isinstance(step, Exception):
                raise step
            return step(*a, **kw)

        out, err = StringIO(), StringIO()
        with mock.patch("ledger.ai.ask_json", side_effect=ask):
            call_command("translate_texts", stdout=out, stderr=err)
        self.assertIn("4 translations added", out.getvalue())
        self.assertEqual(err.getvalue(), "")

    def test_a_failure_never_breaks_saving(self):
        with mock.patch("ledger.ai.ask_json", side_effect=ai.AIError("down")):
            self.assertEqual(translate.ensure("ข้าวมันไก่"), 0)
        self.assertFalse(TextTranslation.objects.exists())


@mock.patch.dict("os.environ", GROQ)
class AIAppLanguageTests(TestCase):
    def test_placeholders_must_survive(self):
        from . import languages

        def answer(system, user, schema, max_tokens=0, effort="low"):
            texts = json.loads(user)["texts"]
            out = []
            for t in texts:
                text = t["text"].replace("%(n)s", "") if "broken" in t["text"] else "DE " + t["text"]
                out.append({"i": t["i"], "lang": "en", "text": text})
            return {"items": out}

        with mock.patch("ledger.ai.ask_json", side_effect=answer):
            got = languages._ai_translate(["%(n)s days", "broken %(n)s", "Rate %% a year"], "de")
        self.assertEqual(got, {"%(n)s days": "DE %(n)s days", "Rate %% a year": "DE Rate %% a year"})
        self.assertTrue(languages.translator_ready("de"))


@mock.patch.dict("os.environ", GROQ)
class AIVoiceTests(TestCase):
    def setUp(self):
        seed()
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.mine = Account.objects.create(name="KBank", currency="THB", owner=self.me)
        self.hers = Account.objects.create(name="Her secret", currency="THB", owner=self.her,
                                           visibility=Account.PERSONAL)
        self.bar = Category.objects.get(name_en="Bar", parent__name_en="Out")

    def test_several_movements_with_dates_and_accounts(self):
        yesterday = (timezone.localdate() - timedelta(days=1)).isoformat()
        future = (timezone.localdate() + timedelta(days=30)).isoformat()
        answer = {"transactions": [
            {"amount": 2, "currency": "eur", "direction": "out", "description": "caffè",
             "category_id": self.bar.pk, "account_id": self.mine.pk, "date": yesterday},
            {"amount": 230.5, "currency": None, "direction": "out", "description": "spesa 7-eleven",
             "category_id": 999999, "account_id": self.hers.pk, "date": future},
        ]}
        with mock.patch("ledger.ai.ask_json", return_value=answer) as ask:
            r = voice.understand("ieri caffè 2 euro con KBank e spesa 230,5", self.me)
        self.assertEqual(r["engine"], "ai")
        first, second = r["items"]
        self.assertEqual((first["amount"], first["currency"], first["date"], first["account"]),
                         ("2.00", "EUR", yesterday, self.mine.pk))
        self.assertEqual(first["category"]["id"], self.bar.pk)
        self.assertEqual(first["description"], "Caffè")
        # Unknown category, someone else's private account, a future day: ignored.
        self.assertIsNone(second["category"])
        self.assertIsNone(second["account"])
        self.assertIsNone(second["date"])
        # The prompt lists only the accounts this person can use.
        system = ask.call_args.args[0]
        self.assertIn("KBank", system)
        self.assertNotIn("Her secret", system)

    def test_own_history_wins_over_the_ai_category(self):
        pet = Category.objects.get(name_en="Pet")
        Transaction.objects.create(account=self.mine, date=date(2026, 1, 1), amount=D("-5"),
                                   original_amount=D("-5"), original_currency="THB",
                                   description="Croccantini", category=pet, created_by=self.me)
        answer = {"transactions": [{"amount": 5, "currency": None, "direction": "out",
                                    "description": "croccantini", "category_id": self.bar.pk,
                                    "account_id": None, "date": None}]}
        with mock.patch("ledger.ai.ask_json", return_value=answer):
            [item] = voice.understand("croccantini 5", self.me)["items"]
        self.assertEqual(item["category"]["id"], pet.pk)

    def test_falls_back_to_the_rules(self):
        with mock.patch("ledger.ai.ask_json", side_effect=ai.AIError("down")):
            r = voice.understand("caffè 2 euro", self.me)
        self.assertEqual(r["engine"], "rules")
        self.assertEqual(r["items"][0]["amount"], "2.00")
        self.assertTrue(r["ai_failed"])             # the page says it was read simply

    def test_endpoint(self):
        self.client.login(username="alex", password="pw-test-123456")
        answer = {"transactions": [{"amount": 12, "currency": "THB", "direction": "in",
                                    "description": "rimborso", "category_id": None,
                                    "account_id": None, "date": None}]}
        with mock.patch("ledger.ai.ask_json", return_value=answer):
            data = self.client.post(reverse("add_parse"), {"text": "rimborso 12 baht"}).json()
        self.assertEqual(data["items"][0]["direction"], "in")


@mock.patch.dict("os.environ", NONE)
class NoAITests(TestCase):
    def test_rules_only(self):
        seed()
        me = User.objects.create_user("alex", password="pw-test-123456")
        with mock.patch("ledger.ai.ask_json") as ask:
            r = voice.understand("caffè 2 euro", me)
        ask.assert_not_called()
        self.assertEqual(r["engine"], "rules")
        self.assertNotIn("ai_failed", r)              # no AI set up: nothing to say


@mock.patch.dict("os.environ", GROQ)
class ReservedForVoiceTests(TestCase):
    """The background translations leave part of Groq's daily tokens for voice
    entry (the day they used it all, voice fell back to the simple rules)."""

    def use(self, tokens):
        from datetime import datetime, timezone as dt_timezone

        from .models import AIUsage
        now = datetime.now(dt_timezone.utc)
        AIUsage.objects.update_or_create(
            day=now.date(), provider="groq", model=ai.model(),
            defaults={"input_tokens": tokens, "output_tokens": 0, "requests": 1,
                      "by_hour": {str(now.hour): [tokens, 1]}})

    def test_background_stops_before_the_reserve(self):
        from django.test import override_settings
        with override_settings(AI_DAILY_TOKENS=200000, AI_RESERVED_TOKENS=40000):
            self.use(100000)
            self.assertTrue(ai.background_allowed())
            self.use(160000)
            self.assertFalse(ai.background_allowed())
            with mock.patch("ledger.ai.ask_json", side_effect=fake_translate) as ask:
                with self.assertRaises(ai.Reserved):
                    translate.ensure_many(["ข้าวมันไก่"], background=True)
                ask.assert_not_called()
                self.assertGreater(translate.ensure_many(["ข้าวมันไก่"]), 0)  # asked by a person: goes

    def test_the_nightly_job_says_why_it_stops(self):
        from django.test import override_settings
        me = User.objects.create_user("alex", password="pw-test-123456")
        acct = Account.objects.create(name="KBank", currency="THB", owner=me)
        with mock.patch("ledger.translate.ensure_later"):        # not right after saving
            Transaction.objects.create(account=acct, date=date(2026, 5, 1), amount=D("-50"),
                                       original_amount=D("-50"), original_currency="THB",
                                       description="ข้าวมันไก่", created_by=me)
        TextTranslation.objects.all().delete()
        out = StringIO()
        with override_settings(AI_DAILY_TOKENS=200000, AI_RESERVED_TOKENS=40000):
            self.use(190000)
            with mock.patch("ledger.ai.ask_json", side_effect=fake_translate) as ask:
                call_command("translate_texts", stdout=out)
            ask.assert_not_called()
        self.assertIn("kept for voice entry", out.getvalue())

    def test_voice_is_not_limited_by_the_reserve(self):
        self.use(195000)
        seed()
        me = User.objects.create_user("alex", password="pw-test-123456")
        answer = {"transactions": [{"amount": 2, "currency": "EUR", "direction": "out",
                                    "description": "caffè", "category_id": None,
                                    "account_id": None, "date": None},
                                   {"amount": 12, "currency": "EUR", "direction": "out",
                                    "description": "pranzo", "category_id": None,
                                    "account_id": None, "date": None}]}
        with mock.patch("ledger.ai.ask_json", return_value=answer):
            r = voice.understand("caffè 2 euro e pranzo 12", me)
        self.assertEqual((r["engine"], len(r["items"])), ("ai", 2))


@mock.patch.dict("os.environ", GROQ)
class Last24HoursTests(TestCase):
    """Groq's "per day" limits count the last 24 hours, not the UTC day."""

    def test_window_crosses_midnight(self):
        from datetime import datetime, timezone as dt_timezone

        from .models import AIUsage
        now = datetime(2026, 12, 2, 9, 30, tzinfo=dt_timezone.utc)
        AIUsage.objects.create(day=date(2026, 12, 1), provider="groq", model="m",
                               by_hour={"8": [50000, 10], "9": [7000, 1], "20": [80000, 30]})
        AIUsage.objects.create(day=date(2026, 12, 2), provider="groq", model="m",
                               by_hour={"3": [60000, 20], "9": [1000, 1]})
        # Yesterday after 09:xx (20:00) and today up to now; yesterday 08:00-09:59 is out.
        self.assertEqual(ai.last_24h(now=now), (141000, 51))

    def test_groqs_own_number_counts_until_its_hours_leave_the_window(self):
        from datetime import datetime, timedelta, timezone as dt_timezone

        from .models import AIUsage
        now = datetime(2026, 12, 2, 9, 30, tzinfo=dt_timezone.utc)
        AIUsage.objects.create(day=date(2026, 12, 1), provider="groq", model="m",
                               by_hour={"10": [30000, 5], "12": [20000, 5]})
        AIUsage.objects.create(day=now.date(), provider="groq", model="m",
                               by_hour={"9": [1000, 1]}, groq_used=199734,
                               groq_used_at=now - timedelta(minutes=20))
        # The app saw 51,000; Groq said 199,734.
        self.assertEqual(ai.last_24h(now=now)[0], 199734)
        # 01/12 10:00 has left the window: 30,000 less.
        self.assertEqual(ai.last_24h(now=now + timedelta(hours=1))[0], 169734)
        # 12:00 too.
        self.assertEqual(ai.last_24h(now=now + timedelta(hours=3))[0], 149734)
        # A day later Groq's number is too old; only the app's count is left.
        self.assertEqual(ai.last_24h(now=now + timedelta(hours=24))[0], 0)

    def test_an_answer_groq_rejects_is_still_counted(self):
        from .models import AIUsage
        resp = mock.Mock(status_code=400, headers={},
                         text='{"error":{"code":"json_validate_failed"}}')
        with mock.patch("ledger.ai.requests.post", return_value=resp):
            with self.assertRaises(ai.BadAnswer):
                ai.ask_json("s" * 300, "u" * 300, {"type": "object"}, max_tokens=4000)
        row = AIUsage.objects.get()
        self.assertEqual((row.input_tokens, row.output_tokens, row.requests), (200, 1000, 1))

    def test_a_429_keeps_groqs_number(self):
        from .models import AIUsage
        resp = mock.Mock(status_code=429, headers={}, text=(
            '{"error":{"message":"Rate limit reached for model `x` on tokens per day (TPD): '
            'Limit 200000, Used 199734, Requested 2130. Please try again in 4m34s."}}'))
        with mock.patch("ledger.ai.requests.post", return_value=resp):
            with self.assertRaises(ai.RateLimited):
                ai.ask_json("s", "u", {"type": "object"})
        row = AIUsage.objects.get()
        self.assertEqual(row.groq_used, 199734)
        self.assertFalse(ai.background_allowed())
