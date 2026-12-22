import random
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from unittest.mock import patch

import make_news

SAMPLES = Path(__file__).parent / "samples"


class NewsTests(unittest.TestCase):
    def test_longest_term(self):
        # 짧은 단어를 먼저 넣어 정렬이 빠지면 실패하게 한다.
        glossary = {"탄핵": "절차", "탄핵소추": "요구"}
        result = make_news.mark_terms("탄핵소추", glossary, make_news.build_term_pattern(glossary))
        self.assertEqual(result.count("<button"), 1)
        self.assertIn(">탄핵소추</button>", result)

    def test_escape(self):
        glossary = {"금리": "이자율"}
        result = make_news.mark_terms("<금리 &", glossary, make_news.build_term_pattern(glossary))
        self.assertTrue(result.startswith("&lt;<button"))
        self.assertTrue(result.endswith("</button> &amp;"))

    @patch("make_news.fetch_xml")
    def test_top_news(self, fetch):
        fetch.return_value = ET.parse(SAMPLES / "top_news.xml")
        first, second = make_news.load_top_news()
        self.assertEqual(first["title"], "환율 변화")
        self.assertEqual(first["outlet_count"], 5)
        self.assertEqual(second["title"], "금리 동결")

    @patch("make_news.fetch_xml")
    def test_trends(self, fetch):
        fetch.return_value = ET.parse(SAMPLES / "trends.xml")
        first, second = make_news.load_trends()
        self.assertEqual(first["articles"][0]["news_title"], "G7 정상회의 개막")
        self.assertEqual(second["articles"], [])

    def test_term_boundary(self):
        # 영문·숫자 용어 뒤에 숫자가 붙은 다른 단어(G70)는 표시하지 않는다.
        glossary = {"G7": "모임"}
        pattern = make_news.build_term_pattern(glossary)
        self.assertNotIn("<button", make_news.mark_terms("제네시스 G70 공개", glossary, pattern))
        self.assertIn(">G7</button>", make_news.mark_terms("G7 정상회의", glossary, pattern))

    @patch("make_news.fetch_xml")
    def test_trend_articles(self, fetch):
        # 관련 기사는 제목 없는 것을 빼고 최대 3개까지만 담는다.
        def news(title):
            return f"<ht:news_item><ht:news_item_title>{title}</ht:news_item_title></ht:news_item>"

        # 트렌드는 5개까지만 읽으므로 경우도 5개다. 4번째는 첫 기사 제목이 빈 경우다.
        cases = [[], ["가"], ["가", "나"], ["", "가", "나", "다", "라"], ["가", "나", "다"]]
        items = "".join(f"<item><title>k{i}</title>{''.join(news(t) for t in c)}</item>" for i, c in enumerate(cases))
        fetch.return_value = ET.fromstring(
            f'<rss xmlns:ht="https://trends.google.com/trending/rss"><channel>{items}</channel></rss>'
        )
        trends = make_news.load_trends()
        expected = [[], ["가"], ["가", "나"], ["가", "나", "다"], ["가", "나", "다"]]
        self.assertEqual([[a["news_title"] for a in t["articles"]] for t in trends], expected)

    @patch("make_news.fetch_xml")
    def test_empty_feed(self, fetch):
        fetch.return_value = ET.fromstring("<rss><channel/></rss>")
        for loader in (make_news.load_trends, make_news.load_top_news):
            with self.subTest(loader=loader), self.assertRaises(ValueError):
                loader()

    def test_section_error(self):
        def fail():
            raise ValueError("형식 오류")

        self.assertEqual(make_news.load_section(fail), (None, "ValueError: 형식 오류"))

    def test_link_scheme(self):
        # 웹 주소만 링크로 만들고, javascript: 같은 주소는 링크를 만들지 않는다.
        self.assertIn('href="https://e.org/a"', make_news.render_link("https://e.org/a", "보기"))
        self.assertIn('href="http://e.org/a"', make_news.render_link("http://e.org/a", "보기"))
        self.assertEqual(make_news.render_link("javascript:alert(1)", "보기"), "")
        self.assertEqual(make_news.render_link("", "보기"), "")

    def test_find_terms(self):
        glossary = {"금리": "a", "환율": "b", "기준금리": "c"}
        pattern = make_news.build_term_pattern(glossary)
        texts = ["환율 오르고 기준금리 동결", "환율 또 올라", "금리 인하"]
        self.assertEqual(make_news.find_terms(texts, pattern), ["환율", "기준금리", "금리"])

    def test_collect_texts_skips_failed(self):
        trends = [{"keyword": "k", "articles": [{"news_title": "t1"}]}]
        self.assertEqual(make_news.collect_texts(trends, None), ["k", "t1"])
        self.assertEqual(make_news.collect_texts(None, [{"title": "n1"}]), ["n1"])

    def test_pick_quiz(self):
        glossary = {f"용어{i}": f"풀이{i}" for i in range(30)}
        # 오늘 나온 용어가 3개 이상이면 문제는 모두 그중에서 나온다.
        today = ["용어1", "용어2", "용어3", "용어4"]
        many = make_news.pick_quiz(today, glossary, random.Random("2026-12-22"))
        self.assertTrue({q["term"] for q in many} <= set(today))

        questions = make_news.pick_quiz(["용어1"], glossary, random.Random("2026-12-22"))
        self.assertEqual(len(questions), 3)
        # 오늘 나온 용어가 먼저 문제로 쓰이고, 모자란 2개는 사전에서 겹치지 않게 채운다.
        self.assertIn("용어1", [q["term"] for q in questions])
        self.assertEqual(len({q["term"] for q in questions}), 3)
        for question in questions:
            self.assertEqual(len(set(question["choices"])), 3)
            self.assertEqual(question["choices"][question["answer"]], glossary[question["term"]])
        # 같은 날짜면 같은 퀴즈가 나온다.
        again = make_news.pick_quiz(["용어1"], glossary, random.Random("2026-12-22"))
        self.assertEqual(questions, again)

    def test_render_quiz_marks_one_answer(self):
        html_text = make_news.render_quiz([{"term": "<금리>", "choices": ["a", "b", "c"], "answer": 2}])
        self.assertEqual(html_text.count('data-correct="1"'), 1)
        self.assertIn('data-correct="1">c</button>', html_text)
        self.assertIn("&lt;금리&gt;", html_text)

    def test_archive_and_new_keywords(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(make_news, "ARCHIVE_DIR", Path(folder) / "archive"):
            # 기록이 하나도 없으면 비교 대상이 없다.
            self.assertIsNone(make_news.load_previous_keywords(date(2026, 12, 22)))

            make_news.save_archive(date(2026, 12, 20), [{"keyword": "가"}], "<p>20일</p>")
            make_news.save_archive(date(2026, 12, 21), [{"keyword": "나"}], "<p>21일</p>")
            make_news.save_archive(date(2026, 12, 22), [{"keyword": "다"}], "<p>22일</p>")

            # 오늘(22일) 기록은 빼고 그 전의 가장 최근 기록(21일)과 비교한다.
            self.assertEqual(make_news.load_previous_keywords(date(2026, 12, 22)), ("2026-12-21", {"나"}))
            archive = Path(folder) / "archive"
            self.assertEqual((archive / "2026-12-21.html").read_text(encoding="utf-8"), "<p>21일</p>")
            index = (archive / "index.html").read_text(encoding="utf-8")
            # 보관 목록은 최신 날짜가 위에 온다.
            self.assertLess(index.index("2026-12-22.html"), index.index("2026-12-20.html"))
