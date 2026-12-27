import io
import json
import random
import tempfile
import unittest
import urllib.error
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from unittest.mock import patch

import make_news

SAMPLES = Path(__file__).parent / "samples"


def block_network(*args, **kwargs):
    raise RuntimeError("테스트에서 실제 인터넷 호출은 금지예요. fetch_xml을 가짜로 바꿔 끼우세요.")


# 테스트마다 fetch_xml을 바꿔 끼우는데, 하나라도 빼먹으면 실제 RSS를 부르게 된다. 여기 한 곳에서 막아 둔다
network_guard = patch("urllib.request.urlopen", block_network)


def setUpModule():
    network_guard.start()


def tearDownModule():
    network_guard.stop()


def http_error(code):
    return urllib.error.HTTPError("https://e.org/rss", code, "오류", None, None)


class FetchRetryTests(unittest.TestCase):
    """구글은 짧은 시간에 여러 번 받으면 429로 거절해서, 429일 때만 쉬었다가 다시 받는다."""

    def fetch(self, *responses):
        # 성공 응답은 바이트(io.BytesIO는 with 문에 쓸 수 있다), 실패는 HTTPError로 준다
        effects = [io.BytesIO(r) if isinstance(r, bytes) else r for r in responses]
        with patch("urllib.request.urlopen", side_effect=effects), patch("make_news.time.sleep") as sleep:
            try:
                return make_news.fetch_xml("https://e.org/rss"), sleep.call_count
            except urllib.error.HTTPError as error:
                return error, sleep.call_count

    def test_retry_after_429(self):
        root, waits = self.fetch(http_error(429), http_error(429), b"<rss><channel/></rss>")
        self.assertEqual(root.tag, "rss")
        self.assertEqual(waits, 2)

    def test_give_up_after_three_429(self):
        error, waits = self.fetch(http_error(429), http_error(429), http_error(429))
        self.assertEqual(error.code, 429)
        self.assertEqual(waits, 2)

    def test_no_retry_on_other_errors(self):
        # 404 같은 오류는 기다려도 그대로라 바로 실패로 넘긴다
        error, waits = self.fetch(http_error(404))
        self.assertEqual(error.code, 404)
        self.assertEqual(waits, 0)


class NewsTests(unittest.TestCase):
    def test_longest_term(self):
        # 짧은 단어를 먼저 넣어 정렬이 빠지면 실패하게 한다.
        glossary = {"탄핵": "절차", "탄핵소추": "요구"}
        result = make_news.mark_terms("탄핵소추", glossary, make_news.build_term_pattern(glossary))
        self.assertEqual(result.count('class="term"'), 1)
        self.assertIn(">탄핵소추</span>", result)

    def test_escape(self):
        glossary = {"금리": "이자율"}
        result = make_news.mark_terms("<금리 &", glossary, make_news.build_term_pattern(glossary))
        self.assertTrue(result.startswith('&lt;<span class="term"'))
        self.assertTrue(result.endswith("</span> &amp;"))

    @patch("make_news.fetch_xml")
    def test_top_news(self, fetch):
        fetch.return_value = ET.parse(SAMPLES / "top_news.xml")
        first, second = make_news.load_top_news()
        self.assertEqual(first["title"], "환율 변화")
        self.assertEqual(first["outlet_count"], 5)
        self.assertEqual(second["title"], "금리 동결")

    @patch("make_news.fetch_xml")
    def test_other_outlets(self, fetch):
        # 묶음 속 다른 언론사 기사를 담고, 이 기사 자신(같은 제목)은 뺀다. &amp; 같은 문자는 되살린다.
        description = (
            '<ol><li><a href="https://e.org/1" target="_blank">금리 동결</a>&nbsp;<font color="#6f6f6f">가신문</font></li>'
            '<li><a href="https://e.org/2" target="_blank">금리 &amp; 환율</a>&nbsp;<font color="#6f6f6f">나일보</font></li></ol>'
        )
        item = ET.Element("item")
        ET.SubElement(item, "title").text = "금리 동결 - 가신문"
        ET.SubElement(item, "source").text = "가신문"
        ET.SubElement(item, "description").text = description
        rss = ET.Element("rss")
        ET.SubElement(rss, "channel").append(item)
        fetch.return_value = rss
        (news,) = make_news.load_top_news()
        self.assertEqual(news["others"], [{"title": "금리 & 환율", "source": "나일보", "url": "https://e.org/2"}])

    def test_render_others(self):
        # 다른 언론사 제목도 이스케이프하고, 웹 주소가 아니면 링크를 만들지 않는다. 없으면 아무것도 만들지 않는다.
        pattern = make_news.build_term_pattern({"x": "y"})
        others = [{"title": "<a>", "source": "가&나", "url": "javascript:alert(1)"}]
        opened = make_news.render_others(others, {}, pattern, True)
        self.assertIn('<details class="others" open>', opened)
        self.assertIn("&lt;a&gt;", opened)
        self.assertIn("가&amp;나", opened)
        self.assertNotIn("javascript", opened)
        self.assertIn('<details class="others">', make_news.render_others(others, {}, pattern, False))
        self.assertEqual(make_news.render_others([], {}, pattern, True), "")

    @patch("make_news.fetch_xml")
    def test_ai_filter(self, fetch):
        # 과학·기술 기사 중 제목에 AI 낱말이 있는 것만, 고른 뒤 정한 개수까지 담는다. 영어 단어 속 AI(AIA)는 뺀다
        titles = ["AIA생명 실적 발표", "오픈AI 새 모델 공개", "환율 급등", "인공지능 교육 확대", "GPT 규제 논의", "LLM 경쟁"]
        items = "".join(f"<item><title>{t}</title></item>" for t in titles)
        fetch.return_value = ET.fromstring(f"<rss><channel>{items}</channel></rss>")
        news = make_news.load_top_news(make_news.TECH_URL, 3, make_news.AI_PATTERN)
        self.assertEqual([n["title"] for n in news], ["오픈AI 새 모델 공개", "인공지능 교육 확대", "GPT 규제 논의"])
        # 묶음 정보(<li>)가 없으면 다룬 언론사 수를 0(모름)으로 둔다
        self.assertEqual(news[0]["outlet_count"], 0)

    @patch("make_news.fetch_xml")
    def test_ai_filter_no_match_is_not_failure(self, fetch):
        # 기사는 왔는데 AI 기사만 없는 날은 "결과 없음"이다. 기사가 아예 없으면 지금처럼 실패로 본다
        fetch.return_value = ET.fromstring("<rss><channel><item><title>환율 급등</title></item></channel></rss>")
        self.assertEqual(make_news.load_top_news(make_news.TECH_URL, 3, make_news.AI_PATTERN), [])
        fetch.return_value = ET.fromstring("<rss><channel/></rss>")
        with self.assertRaises(ValueError):
            make_news.load_top_news(make_news.TECH_URL, 3, make_news.AI_PATTERN)

    def test_render_empty_section(self):
        # 빈 결과는 실패 문구가 아니라 "없어요" 안내로 보여준다
        pattern = make_news.build_term_pattern({"x": "y"})
        html_text = make_news.render_top_news([], None, {}, pattern, empty_text="오늘은 AI 기사가 없어요.")
        self.assertIn('<p class="empty">오늘은 AI 기사가 없어요.</p>', html_text)
        self.assertNotIn("가져오기 실패", html_text)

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
        self.assertNotIn('class="term"', make_news.mark_terms("제네시스 G70 공개", glossary, pattern))
        self.assertIn(">G7</span>", make_news.mark_terms("G7 정상회의", glossary, pattern))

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
    def test_section_news_url_and_count(self, fetch):
        # 분야별 뉴스는 같은 함수로 다른 주소를 읽고, 정한 개수까지만 담는다.
        fetch.return_value = ET.parse(SAMPLES / "top_news.xml")
        news = make_news.load_top_news("https://e.org/economy", 1)
        fetch.assert_called_once_with("https://e.org/economy")
        self.assertEqual([n["title"] for n in news], ["환율 변화"])

    @patch("make_news.fetch_xml")
    def test_geeknews(self, fetch):
        atom = """<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><title>Git 3.0 예고</title><link rel="alternate" href="https://news.hada.io/topic?id=1"/>
            <published>2026-12-22T13:00:00+00:00</published>
            <content type="html">&lt;ul&gt;&lt;li&gt;첫 &lt;b&gt;요약&lt;/b&gt; &amp;amp; 설명&lt;/li&gt;&lt;li&gt;&lt;/li&gt;&lt;li&gt;둘째&lt;/li&gt;&lt;li&gt;셋째&lt;/li&gt;&lt;/ul&gt;</content>
          </entry>
          <entry><title>요약 없는 글</title></entry>
        </feed>"""
        fetch.return_value = ET.fromstring(atom)
        first, second = make_news.load_geeknews()
        # 태그는 지우고 &amp; 같은 문자는 되살리며, 빈 줄은 빼고 앞의 2줄만 담는다.
        self.assertEqual(first["summary"], ["첫 요약 & 설명", "둘째"])
        self.assertEqual(first["url"], "https://news.hada.io/topic?id=1")
        self.assertEqual(first["time"], "12/22 22:00")
        self.assertEqual((second["summary"], second["url"], second["time"]), ([], "", ""))

    def test_render_geeknews(self):
        posts = [
            {"title": "<AI>", "url": "https://e.org/1", "summary": ["a < b"], "time": "12/22 22:00"},
            {"title": "요약 없음", "url": "", "summary": [], "time": ""},
        ]
        html_text = make_news.render_geeknews(posts, None, {}, make_news.build_term_pattern({"x": "y"}))
        self.assertIn("&lt;AI&gt;", html_text)
        self.assertIn("<li>a &lt; b</li>", html_text)
        # 요약이 없는 글에는 빈 목록을 만들지 않는다.
        self.assertEqual(html_text.count('<ul class="summary">'), 1)
        self.assertIn("가져오기 실패: 오류", make_news.render_geeknews(None, "오류", {}, None))

    def test_render_title(self):
        # 제목은 링크가 되고, 쓸 수 없는 주소면 링크 없이 글자만 남는다.
        glossary = {"금리": "이자율"}
        pattern = make_news.build_term_pattern(glossary)
        linked = make_news.render_title("https://e.org/a", "금리 동결", glossary, pattern)
        self.assertTrue(linked.startswith('<a href="https://e.org/a"'))
        self.assertIn('class="term"', linked)
        plain = make_news.render_title("javascript:alert(1)", "금리 동결", glossary, pattern)
        self.assertNotIn("<a ", plain)
        self.assertIn('class="term"', plain)

    def test_render_top_news_outlet_count(self):
        # 언론사 수는 5곳보다 적을 때만 보여준다(5곳은 거의 모든 기사라 정보가 없다).
        news = [
            {"title": "a", "source": "s", "url": "", "outlet_count": 5, "others": [], "time": "12/22 10:00"},
            {"title": "b", "source": "s", "url": "", "outlet_count": 2, "others": [], "time": ""},
        ]
        html_text = make_news.render_top_news(news, None, {}, make_news.build_term_pattern({"x": "y"}))
        self.assertNotIn("5곳", html_text)
        self.assertIn("언론사 2곳이 다룸", html_text)
        # 묶음 정보가 없는 기사(outlet_count 0, 예: 과학·기술 분야)는 몇 곳이 다뤘는지 모르므로 표시하지 않는다
        unknown = [{"title": "c", "source": "s", "url": "", "outlet_count": 0, "others": [], "time": ""}]
        self.assertNotIn("곳이 다룸", make_news.render_top_news(unknown, None, {}, make_news.build_term_pattern({"x": "y"})))
        self.assertNotIn("기사 보기", html_text)

    def test_render_trends_folds_other_articles(self):
        # 대표 기사만 보이고, 나머지 기사는 "관련 기사 N개 더" 안에 접어 둔다.
        def article(title):
            return {"news_title": title, "news_source": "s", "news_url": "https://e.org/" + title}

        trends = [
            {"keyword": "k1", "traffic": "1+", "articles": [article("t1"), article("t2"), article("t3")]},
            {"keyword": "k2", "traffic": "1+", "articles": [article("t4")]},
        ]
        html_text = make_news.render_trends(trends, None, {}, make_news.build_term_pattern({"x": "y"}), set())
        self.assertEqual(html_text.count('<details class="more">'), 1)
        self.assertIn("관련 기사 2개 더", html_text)
        folded = html_text.split('<details class="more">')[1]
        self.assertIn(">t2</a>", folded)
        self.assertIn(">t3</a>", folded)
        self.assertNotIn(">t1</a>", folded)

    def test_collect_texts_many_sections(self):
        texts = make_news.collect_texts(None, [{"title": "경제"}], None, [{"title": "IT"}])
        self.assertEqual(texts, ["경제", "IT"])

    def test_glossary_rules(self):
        # 사전에 같은 단어가 두 번 들어가면 json이 앞의 풀이를 조용히 버리므로 직접 센다.
        pairs = json.loads(make_news.GLOSSARY_PATH.read_text(encoding="utf-8"), object_pairs_hook=list)
        terms = [term for term, _ in pairs]
        self.assertEqual(len(terms), len(set(terms)))
        # 1글자 단어는 다른 단어 안에서 잘못 표시되기 쉬워 넣지 않는다(與·野 같은 한자 줄임말은 예외).
        self.assertEqual([t for t in terms if len(t) < 2 and t not in ("與", "野")], [])
        self.assertTrue(all(definition.strip() for _, definition in pairs))

    @patch("make_news.fetch_xml")
    def test_empty_feed(self, fetch):
        fetch.return_value = ET.fromstring("<rss><channel/></rss>")
        for loader in (make_news.load_trends, make_news.load_top_news, make_news.load_geeknews):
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
        # 읽을 수 없게 깨진 주소 하나 때문에 페이지 전체가 안 만들어지면 안 된다
        self.assertEqual(make_news.render_link("http://[깨진주소", "보기"), "")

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

    def test_render_quiz_one_at_a_time(self):
        # 첫 문제만 보이고, 마지막 문제에는 "다음 문제" 버튼이 없다.
        question = {"term": "t", "choices": ["a", "b", "c"], "answer": 0}
        blocks = make_news.render_quiz([question] * 3).split("\n")
        self.assertEqual([block.startswith('<div class="quiz" hidden>') for block in blocks], [False, True, True])
        self.assertEqual(["다음 문제" in block for block in blocks], [True, True, False])
        self.assertIn("1 / 3", blocks[0])

    def test_render_defs(self):
        # 제목에 나온 단어 풀이를 펼쳐 두고, 풀이도 이스케이프한다. 단어가 없으면 빈 목록을 만들지 않는다.
        glossary = {"금리": "이자 & 비율"}
        pattern = make_news.build_term_pattern(glossary)
        defs = make_news.render_defs("금리 동결", glossary, pattern)
        self.assertIn("<li><b>금리</b> 이자 &amp; 비율</li>", defs)
        self.assertEqual(make_news.render_defs("환율 변화", glossary, pattern), "")

    def test_lead_and_rest(self):
        # 앞의 lead개만 크게 보여주고 나머지는 "N개 더 보기" 안에 접어 둔다.
        news = [{"title": t, "source": "s", "url": "https://e.org/" + t, "outlet_count": 5, "others": [], "time": ""} for t in "abc"]
        html_text = make_news.render_top_news(news, None, {}, make_news.build_term_pattern({"x": "y"}), lead=1)
        self.assertEqual(html_text.count('class="card lead"'), 1)
        lead, rest = html_text.split('<details class="rest card">')
        self.assertIn(">a</a>", lead)
        self.assertIn("2개 더 보기", rest)
        self.assertIn(">b</a>", rest)
        self.assertIn(">c</a>", rest)
        # 기본값은 꼭 알 것 3개라 3개뿐이면 접을 것이 없다.
        self.assertNotIn("더 보기", make_news.render_top_news(news, None, {}, make_news.build_term_pattern({"x": "y"})))

    def test_archive_and_new_keywords(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(make_news, "ARCHIVE_DIR", Path(folder) / "archive"):
            # 기록이 하나도 없으면 비교 대상이 없다.
            self.assertIsNone(make_news.load_previous(date(2026, 12, 22)))

            make_news.save_archive(date(2026, 12, 20), [{"keyword": "가"}], {"제목20"}, "<p>20일</p>")
            make_news.save_archive(date(2026, 12, 21), [{"keyword": "나"}], {"제목21"}, "<p>21일</p>")
            make_news.save_archive(date(2026, 12, 22), [{"keyword": "다"}], {"제목22"}, "<p>22일</p>")

            # 오늘(22일) 기록은 빼고 그 전의 가장 최근 기록(21일)과 비교한다.
            self.assertEqual(make_news.load_previous(date(2026, 12, 22)), ("2026-12-21", {"나"}, {"제목21"}))
            archive = Path(folder) / "archive"
            self.assertEqual((archive / "2026-12-21.html").read_text(encoding="utf-8"), "<p>21일</p>")
            index = (archive / "index.html").read_text(encoding="utf-8")
            # 보관 목록은 최신 날짜가 위에 온다.
            self.assertLess(index.index("2026-12-22.html"), index.index("2026-12-20.html"))

            # 뉴스 제목을 저장하기 전의 예전 기록은 제목 자리가 None이다(빈 집합이면 모든 뉴스가 NEW가 된다).
            (archive / "2026-12-23.json").write_text('{"keywords": ["라"]}', encoding="utf-8")
            self.assertEqual(make_news.load_previous(date(2026, 12, 24)), ("2026-12-23", {"라"}, None))

    def test_collect_titles(self):
        # 본 기사 제목과 묶음 속 다른 언론사 제목을 모두 담고, 묶음이 없는 긱뉴스 글도 담는다. 실패한 영역(None)은 건너뛴다.
        news = [{"title": "가", "others": [{"title": "나"}]}]
        posts = [{"title": "다"}]
        self.assertEqual(make_news.collect_titles(news, None, posts), {"가", "나", "다"})

    def test_is_new_by_cluster(self):
        # 묶음 속 제목 하나만 지난 기록과 같아도 어제부터 이어지는 이야기로 본다.
        news = {"title": "오늘 제목", "others": [{"title": "어제 제목"}, {"title": "다른 제목"}]}
        self.assertFalse(make_news.is_new(news, {"어제 제목"}))
        self.assertTrue(make_news.is_new(news, {"전혀 다른 제목"}))
        # 지난 기록이 없거나 비교할 수 없으면(None) NEW를 붙이지 않는다.
        self.assertEqual(make_news.new_badge(news, None), "")
        self.assertIn("NEW", make_news.new_badge(news, {"전혀 다른 제목"}))

    def test_render_new_badge(self):
        # 지난 기록에 없던 뉴스에만 NEW가 붙고, 접힌 목록 안에도 붙는다.
        news = [
            {"title": t, "source": "s", "url": "", "outlet_count": 5, "others": [], "time": ""} for t in ("어제", "새것", "접힌새것")
        ]
        pattern = make_news.build_term_pattern({"x": "y"})
        html_text = make_news.render_top_news(news, None, {}, pattern, lead=2, previous_titles={"어제"})
        self.assertEqual(html_text.count('class="new"'), 2)
        self.assertIn('접힌새것 <span class="new">', html_text)
        self.assertNotIn('class="new"', make_news.render_top_news(news, None, {}, pattern))

    def run_main(self, folder, fail_url=None):
        """가짜 RSS로 main()을 돌린다. fail_url을 주면 그 주소만 가져오기에 실패한다. 결과 파일은 임시 폴더에 둔다."""
        atom = """<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><title>긱뉴스 글</title><link href="https://news.hada.io/topic?id=1"/></entry></feed>"""

        def fake_fetch(url):
            if url == fail_url:
                raise ValueError("가짜 실패")
            if url == make_news.GEEKNEWS_URL:
                return ET.fromstring(atom)
            if url == make_news.TRENDS_URL:
                return ET.parse(SAMPLES / "trends.xml")
            return ET.parse(SAMPLES / "top_news.xml")

        archive = Path(folder) / "archive"
        output = Path(folder) / "news.html"
        with patch("make_news.fetch_xml", fake_fetch), patch.object(make_news, "ARCHIVE_DIR", archive), \
                patch.object(make_news, "OUTPUT_PATH", output), patch("sys.argv", ["make_news.py", "--no-open"]), \
                patch("builtins.print"):
            make_news.main()
        return output.read_text(encoding="utf-8"), archive

    def test_main_skips_archive_on_failure(self):
        # 한 영역만 실패해도 나머지는 보여주고, 실패 이유를 화면에 남기며, 그날 보관은 하지 않는다.
        with tempfile.TemporaryDirectory() as folder:
            page, archive = self.run_main(folder, fail_url=make_news.ECONOMY_URL)
            self.assertIn("가져오기 실패: ValueError: 가짜 실패", page)
            # 실패하지 않은 주요 뉴스와 긱뉴스는 그대로 나온다
            self.assertIn('<div class="must"><article class="card lead">', page)
            self.assertIn("긱뉴스 글", page)
            self.assertFalse(archive.exists())

    def test_main_keeps_page_when_everything_fails(self):
        # 모두 실패하면 먼저 만든 페이지를 두고 실패(코드 1)로 끝난다. 그래야 run.bat 창이 멈춰 이유를 볼 수 있다.
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "news.html"
            output.write_text("먼저 만든 페이지", encoding="utf-8")
            with patch("make_news.fetch_xml", side_effect=ValueError("가짜 실패")), \
                    patch.object(make_news, "ARCHIVE_DIR", Path(folder) / "archive"), \
                    patch.object(make_news, "OUTPUT_PATH", output), \
                    patch("sys.argv", ["make_news.py", "--no-open"]), patch("builtins.print"):
                with self.assertRaises(SystemExit) as stopped:
                    make_news.main()
            # 글자를 넣어 끝내면 그 글자가 화면에 나오고 종료 코드는 1이 된다
            self.assertIn("ValueError: 가짜 실패", stopped.exception.code)
            self.assertEqual(output.read_text(encoding="utf-8"), "먼저 만든 페이지")

    def test_main_archives_when_all_succeed(self):
        # 모든 영역이 성공하면 그날 키워드와 뉴스 제목을 보관한다.
        with tempfile.TemporaryDirectory() as folder:
            page, archive = self.run_main(folder)
            self.assertNotIn("가져오기 실패", page)
            # 세계·AI 칸도 나온다. 예시 RSS에는 AI 기사가 없어 AI 칸은 "없어요" 안내가 나온다
            self.assertIn('id="world"', page)
            self.assertIn('id="ai"', page)
            self.assertIn('<p class="empty">', page)
            (record_path,) = archive.glob("*.json")
            record = json.loads(record_path.read_text(encoding="utf-8"))
            self.assertIn("환율 변화", record["titles"])
            self.assertIn("긱뉴스 글", record["titles"])
            self.assertTrue(record["keywords"])
            self.assertTrue((archive / "index.html").exists())
            # 오늘 페이지와 보관 페이지 모두 넘겨 보기 줄에 그 날짜를 담고, 각자 위치에서 날짜 목록을 읽는다
            day = record_path.stem
            self.assertIn(f'<nav class="days" data-date="{day}" data-base="archive/">', page)
            self.assertIn('<script src="archive/dates.js"></script>', page)
            saved = (archive / f"{day}.html").read_text(encoding="utf-8")
            self.assertIn(f'<nav class="days" data-date="{day}" data-base="">', saved)
            self.assertIn('<script src="dates.js"></script>', saved)
            # 지난 날짜로 갔다가 돌아올 수 있게 보관 페이지에만 "오늘 뉴스" 버튼이 있다(오늘 페이지에는 필요 없다)
            self.assertIn('<a class="home" href="../news.html">오늘 뉴스 →</a>', saved)
            self.assertNotIn('class="home"', page)
            # 넘겨 보기 버튼이 퀴즈의 "다음 문제"(.next)와 이름이 겹치면 퀴즈 여백·스크립트가 넘겨 보기에도 걸린다
            self.assertIn('<a class="days-next" hidden></a>', saved)
            self.assertNotIn('<a class="next"', saved)

    def test_archive_dates_js(self):
        # 넘겨 보기용 날짜 목록은 보관한 날짜만, 최신 순서로 담는다(index.html 같은 파일은 빼고)
        with tempfile.TemporaryDirectory() as folder, patch.object(make_news, "ARCHIVE_DIR", Path(folder)):
            for day in (date(2026, 12, 22), date(2026, 12, 24), date(2026, 12, 23)):
                make_news.save_archive(day, [{"keyword": "k"}], set(), "<p></p>")
            text = (Path(folder) / "dates.js").read_text(encoding="utf-8")
            prefix = "var ARCHIVE_DATES = "
            self.assertTrue(text.startswith(prefix))
            self.assertEqual(json.loads(text[len(prefix):].strip().rstrip(";")), ["2026-12-24", "2026-12-23", "2026-12-22"])
