"""오늘의 쉬운 뉴스: 구글 트렌드·구글 뉴스·긱뉴스 RSS를 모아 news.html로 만들고 브라우저로 연다."""

import argparse
import html
import json
import random
import re
import sys
import time
import urllib.error
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).parent
GLOSSARY_PATH = BASE_DIR / "glossary.json"
OUTPUT_PATH = BASE_DIR / "news.html"
ARCHIVE_DIR = BASE_DIR / "archive"
DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")

TRENDS_URL = "https://trends.google.com/trending/rss?geo=KR"
TOP_NEWS_URL = "https://news.google.com/rss?hl=ko&gl=KR&ceid=KR:ko"
HT_NS = "{https://trends.google.com/trending/rss}"
# 구글 뉴스 분야별 RSS. 순수 "정치" 분야는 없어 정치 기사가 대부분인 "대한민국" 분야를 쓴다
ECONOMY_URL = "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=ko&gl=KR&ceid=KR:ko"
NATION_URL = "https://news.google.com/rss/headlines/section/topic/NATION?hl=ko&gl=KR&ceid=KR:ko"
WORLD_URL = "https://news.google.com/rss/headlines/section/topic/WORLD?hl=ko&gl=KR&ceid=KR:ko"
# 구글 뉴스에 AI 분야는 없어, "과학·기술" 분야에서 제목에 AI 낱말이 있는 기사만 고른다.
# 검색 RSS("AI")는 중요도가 아니라 검색어와 맞는 순서라 홍보 기사가 앞에 섞여서 쓰지 않았다(2026-12-27 비교)
TECH_URL = "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=ko&gl=KR&ceid=KR:ko"
# 영어 단어 속 AI(예: AIA생명)는 빼려고 AI 앞뒤에 영문자가 붙은 것은 고르지 않는다. 챗GPT는 GPT로 잡힌다
AI_PATTERN = re.compile(r"(?<![A-Za-z])AI(?![A-Za-z])|인공지능|GPT|LLM|OpenAI|제미나이")
# 긱뉴스: 개발·IT 소식마다 한국어 요약이 붙어 있어 AI 없이도 내용을 짧게 보여줄 수 있다
GEEKNEWS_URL = "https://news.hada.io/rss/news"
ATOM_NS = "{http://www.w3.org/2005/Atom}"

ITEM_COUNT = 5
SECTION_COUNT = 3
# 첫 화면에 크게(단어 풀이까지 펼쳐) 보여줄 주요 뉴스 수. 나머지는 접어 둔다
MUST_COUNT = 3
SUMMARY_LINES = 2
KST = timezone(timedelta(hours=9))
# 구글은 짧은 시간에 여러 번 받으면 429(요청이 너무 많음)로 거절하는데, 잠시 뒤에는 대개 받아진다
# (2026-12-27 GitHub 서버 시험 2번 중 1번이 429였고, 12분 뒤에는 성공). 그래서 30초씩 쉬며 2번 더 받는다
RETRY_COUNT = 2
RETRY_WAIT_SECONDS = 30


def fetch_xml(url):
    # 기본 User-Agent로 요청하면 거절하는 경우가 있어 일반 브라우저 값으로 보낸다
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(RETRY_COUNT + 1):
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return ET.fromstring(response.read())
        except urllib.error.HTTPError as error:
            # 429만 기다리면 풀린다. 404 같은 다른 오류는 기다려도 그대로라 바로 실패로 넘긴다
            if error.code != 429 or attempt == RETRY_COUNT:
                raise
            time.sleep(RETRY_WAIT_SECONDS)


def to_kst_text(pub_date):
    if not pub_date:
        return ""
    return parsedate_to_datetime(pub_date).astimezone(KST).strftime("%m/%d %H:%M")


def load_trends():
    root = fetch_xml(TRENDS_URL)
    trends = []
    for item in root.iter("item"):
        articles = [
            {
                "news_title": news.findtext(f"{HT_NS}news_item_title", ""),
                "news_source": news.findtext(f"{HT_NS}news_item_source", ""),
                "news_url": news.findtext(f"{HT_NS}news_item_url", ""),
            }
            for news in item.findall(f"{HT_NS}news_item")
            # 제목 없는 기사는 화면에 빈 줄만 남기므로 처음부터 뺀다
            if news.findtext(f"{HT_NS}news_item_title", "")
        ][:3]
        trends.append({
            "keyword": item.findtext("title", ""),
            "traffic": item.findtext(f"{HT_NS}approx_traffic", ""),
            "articles": articles,
        })
        if len(trends) == ITEM_COUNT:
            break
    if not trends:
        # 항목이 0개면 RSS 형식이 바뀐 것일 가능성이 커서 "결과 없음"이 아니라 실패로 본다
        raise ValueError("RSS에 항목이 없습니다. 형식이 바뀌었을 수 있습니다.")
    return trends


def load_top_news(url=TOP_NEWS_URL, count=ITEM_COUNT, title_filter=None):
    """구글 뉴스 RSS를 읽는다. 주요 뉴스와 분야별(경제·대한민국·세계·과학기술) 뉴스가 같은 형식이라 함께 쓴다.
    title_filter(정규식)를 주면 제목이 맞는 기사만 담는다. 이때 맞는 기사가 없으면 실패가 아니라 빈 목록이다."""
    root = fetch_xml(url)
    news_list = []
    item_seen = False
    for item in root.iter("item"):
        item_seen = True
        source = item.findtext("source", "")
        title = item.findtext("title", "")
        # 제목이 "기사 제목 - 언론사" 형태로 와서 끝의 언론사 이름을 뗀다
        suffix = f" - {source}"
        if source and title.endswith(suffix):
            title = title[: -len(suffix)]
        if title_filter and not title_filter.search(title):
            continue
        # description에 같은 사건을 다룬 기사 목록(<li>)이 들어 있어, 그 수를 "다룬 언론사 수"로 쓴다.
        # 과학·기술 분야처럼 목록이 없는 기사는 몇 곳이 다뤘는지 모르므로 0(모름)으로 둔다
        description = item.findtext("description", "")
        outlet_count = description.count("<li>")
        # 한 언론사 제목만 보면 그 언론사의 시각만 보게 되어, 같은 묶음의 다른 언론사 제목도 담아 둔다.
        # 묶음의 첫 기사는 보통 이 기사 자신이라 제목이 같은 것은 뺀다
        others = [
            {"title": html.unescape(other_title), "source": html.unescape(other_source), "url": html.unescape(other_url)}
            for other_url, other_title, other_source in re.findall(
                r'<li><a href="([^"]*)"[^>]*>(.*?)</a>.*?<font[^>]*>(.*?)</font></li>', description, re.S
            )
            if html.unescape(other_title) != title
        ]
        news_list.append({
            "title": title,
            "source": source,
            "url": item.findtext("link", ""),
            "outlet_count": outlet_count,
            "others": others,
            "time": to_kst_text(item.findtext("pubDate", "")),
        })
        if len(news_list) == count:
            break
    # 항목이 하나도 없으면 RSS 형식이 바뀐 것으로 보고 실패로 둔다. 골라낸 결과만 0개인 것은 "결과 없음"이다
    if not item_seen:
        raise ValueError("RSS에 항목이 없습니다. 형식이 바뀌었을 수 있습니다.")
    return news_list


def load_geeknews():
    root = fetch_xml(GEEKNEWS_URL)
    posts = []
    for entry in root.findall(f"{ATOM_NS}entry")[:ITEM_COUNT]:
        link = entry.find(f"{ATOM_NS}link")
        # 본문(content)은 <li> 목록으로 된 요약이라, 앞의 몇 줄만 글자로 뽑는다
        content = entry.findtext(f"{ATOM_NS}content", "")
        summary = [
            html.unescape(re.sub(r"<[^>]+>", "", line)).strip()
            for line in re.findall(r"<li>(.*?)</li>", content, re.S)
        ]
        published = entry.findtext(f"{ATOM_NS}published", "")
        posts.append({
            "title": entry.findtext(f"{ATOM_NS}title", ""),
            "url": link.get("href", "") if link is not None else "",
            "summary": [line for line in summary if line][:SUMMARY_LINES],
            "time": datetime.fromisoformat(published).astimezone(KST).strftime("%m/%d %H:%M") if published else "",
        })
    if not posts:
        raise ValueError("RSS에 항목이 없습니다. 형식이 바뀌었을 수 있습니다.")
    return posts


def load_section(loader):
    """(결과, 오류 문구)를 돌려준다. 한 영역이 실패해도 다른 영역은 보여주기 위해서다."""
    try:
        return loader(), None
    except Exception as error:  # 네트워크·형식 오류 모두 화면에 이유를 보여준다
        return None, f"{type(error).__name__}: {error}"


def build_term_pattern(glossary):
    # 긴 단어부터 맞춰야 "탄핵소추"가 "탄핵"으로 잘못 표시되지 않는다
    terms = sorted(glossary, key=len, reverse=True)
    # 영문·숫자로 끝나는 용어는 뒤에 영문·숫자가 이어지면 다른 단어다 (예: "G7"과 차종 "G70")
    return re.compile("|".join(
        re.escape(term) + ("(?![0-9A-Za-z])" if re.search(r"[0-9A-Za-z]$", term) else "")
        for term in terms
    ))


def mark_terms(text, glossary, pattern):
    """사전에 있는 단어를 누를 수 있는 글자로 바꾸고, 나머지는 HTML 이스케이프한다."""
    parts = []
    last = 0
    for match in pattern.finditer(text):
        parts.append(html.escape(text[last:match.start()]))
        term = match.group()
        # 제목 전체가 링크라서 버튼은 링크 안에 넣을 수 없다. span에 버튼 역할을 주고, 누를 때 링크 이동은 스크립트가 막는다
        parts.append(
            f'<span class="term" role="button" tabindex="0" data-term="{html.escape(term)}" '
            f'data-def="{html.escape(glossary[term])}">{html.escape(term)}</span>'
        )
        last = match.end()
    parts.append(html.escape(text[last:]))
    return "".join(parts)


def render_link(url, label):
    # RSS에 javascript: 같은 주소가 섞여 들어와도 누를 수 있는 링크가 되지 않게 웹 주소만 허용한다
    try:
        scheme = urlparse(url).scheme
    except ValueError:  # "http://["처럼 깨진 주소
        return ""
    if scheme not in ("http", "https"):
        return ""
    return f'<a href="{html.escape(url)}" target="_blank" rel="noopener">{label}</a>'


def render_title(url, title, glossary, pattern):
    """제목을 누르면 기사가 열리게 한다. 쓸 수 없는 주소면 제목만 글자로 둔다."""
    marked = mark_terms(title, glossary, pattern)
    return render_link(url, marked) or marked


def render_error(error):
    return f'<p class="error">가져오기 실패: {html.escape(error)}</p>'


def render_rest(items_html, count):
    """1위 말고 나머지는 접어 둔다. 한 번에 다 보여주면 관심 없는 사람에게는 양이 너무 많다.
    접힌 목록 안의 단어를 눌러도 풀이가 보이도록 풀이 칸(.def)을 함께 둔다."""
    return (
        f'<details class="rest card"><summary>{count}개 더 보기</summary>'
        f'<ul>{items_html}</ul><p class="def" hidden></p></details>'
    )


def render_defs(title, glossary, pattern):
    """제목에 나온 어려운 단어의 풀이를 제목 바로 밑에 펼쳐 둔다. 누르지 않아도 읽히게 하려고."""
    items = "".join(
        f"<li><b>{html.escape(term)}</b> {html.escape(glossary[term])}</li>"
        for term in find_terms([title], pattern)
    )
    return f'<ul class="defs">{items}</ul>' if items else ""


def render_trends(trends, error, glossary, pattern, new_keywords):
    if error:
        return render_error(error)

    def keyword_html(trend):
        badge = ' <span class="new">NEW</span>' if trend["keyword"] in new_keywords else ""
        return (
            f'<span class="keyword">{mark_terms(trend["keyword"], glossary, pattern)}{badge}</span>'
            f' <span class="traffic">검색 {html.escape(trend["traffic"])}</span>'
        )

    trend = trends[0]
    if trend["articles"]:
        article = trend["articles"][0]
        news_html = (
            f'<p class="title">{render_title(article["news_url"], article["news_title"], glossary, pattern)}</p>'
            f'<p class="meta">{html.escape(article["news_source"])}</p>'
        )
        more_articles = trend["articles"][1:]
        if more_articles:
            # 대표 기사만 보이고 같은 키워드의 나머지 기사는 접어 둔다
            items = "".join(
                f'<li>{render_title(more["news_url"], more["news_title"], glossary, pattern)}'
                f' <span class="meta">{html.escape(more["news_source"])}</span></li>'
                for more in more_articles
            )
            news_html += (
                f'<details class="more"><summary>관련 기사 {len(more_articles)}개 더</summary>'
                f'<ul>{items}</ul></details>'
            )
    else:
        news_html = '<p class="meta">관련 기사 없음</p>'
    html_parts = [
        f'<article class="card lead"><p class="rank">1</p><p class="headword">{keyword_html(trend)}</p>'
        f'{news_html}<p class="def" hidden></p></article>'
    ]

    rest = trends[1:]
    if rest:
        # 나머지 키워드는 대표 기사 제목 하나만 붙여 접어 둔다
        items = []
        for rank, trend in enumerate(rest, 2):
            article = trend["articles"][0] if trend["articles"] else None
            title = (
                f'<br>{render_title(article["news_url"], article["news_title"], glossary, pattern)}' if article else ""
            )
            items.append(f'<li><b>{rank}</b> {keyword_html(trend)}{title}</li>')
        html_parts.append(render_rest("".join(items), len(rest)))
    return "\n".join(html_parts)


def render_others(others, glossary, pattern, open_list):
    """같은 일을 다른 언론사는 어떤 제목으로 썼는지 보여준다. 어느 언론사가 묶일지는 구글이 정하고,
    우리는 언론사 성향을 판단하거나 표시하지 않는다. open_list가 False면 접어 둔다(분야별 카드는 양을 줄이려고)."""
    if not others:
        return ""
    items = "".join(
        f'<li>{render_title(other["url"], other["title"], glossary, pattern)}'
        f' <span class="meta">{html.escape(other["source"])}</span></li>'
        for other in others
    )
    return (
        f'<details class="others"{" open" if open_list else ""}>'
        f'<summary>다른 언론사는 이렇게 썼어요 ({len(others)})</summary><ul>{items}</ul></details>'
    )


def render_top_news(news_list, error, glossary, pattern, lead=MUST_COUNT, open_others=True, previous_titles=None,
                    empty_text="오늘은 보여줄 기사가 없어요."):
    """앞의 lead개는 크게, 단어 풀이와 다른 언론사 제목까지 보여주고 나머지는 접어 둔다.
    previous_titles(지난 기록의 제목)가 있으면 지난 기록에 없던 뉴스에 NEW를 붙인다.
    기사를 골라 담는 영역(AI)은 결과가 0개일 수 있어, 그때는 실패와 다른 empty_text를 보여준다."""
    if error:
        return render_error(error)
    if not news_list:
        return f'<p class="empty">{html.escape(empty_text)}</p>'
    cards = []
    for rank, news in enumerate(news_list[:lead], 1):
        meta = [html.escape(news["source"])]
        # 구글은 묶음 기사를 최대 5개까지만 줘서 5곳이면 정확한 수를 모르고, 거의 모든 기사가 5곳이라
        # 늘 같은 문구만 반복된다. 그래서 5곳보다 적을 때만 수를 보여준다
        if 0 < news["outlet_count"] < 5:
            meta.append(f'언론사 {news["outlet_count"]}곳이 다룸')
        if news["time"]:
            meta.append(html.escape(news["time"]))
        cards.append(
            f'<article class="card lead"><p class="rank">{rank}</p>'
            f'<p class="title">{render_title(news["url"], news["title"], glossary, pattern)}'
            f'{new_badge(news, previous_titles)}</p>'
            f'<p class="meta">{" · ".join(meta)}</p>'
            f'{render_defs(news["title"], glossary, pattern)}<p class="def" hidden></p>'
            f'{render_others(news["others"], glossary, pattern, open_others)}</article>'
        )
    rest = news_list[lead:]
    if rest:
        items = "".join(
            f'<li>{render_title(news["url"], news["title"], glossary, pattern)}{new_badge(news, previous_titles)}'
            f' <span class="meta">{html.escape(news["source"])}</span></li>'
            for news in rest
        )
        cards.append(render_rest(items, len(rest)))
    return "\n".join(cards)


def render_geeknews(posts, error, glossary, pattern, previous_titles=None):
    if error:
        return render_error(error)
    post = posts[0]
    lines = "".join(f"<li>{html.escape(line)}</li>" for line in post["summary"])
    summary = f'<ul class="summary">{lines}</ul>' if lines else ""
    html_parts = [
        f'<article class="card lead"><p class="rank">1</p>'
        f'<p class="title">{render_title(post["url"], post["title"], glossary, pattern)}'
        f'{new_badge(post, previous_titles)}</p>'
        f"{summary}"
        f'<p class="meta">긱뉴스{" · " + html.escape(post["time"]) if post["time"] else ""}</p>'
        f'<p class="def" hidden></p></article>'
    ]
    rest = posts[1:]
    if rest:
        items = "".join(
            f'<li>{render_title(other["url"], other["title"], glossary, pattern)}{new_badge(other, previous_titles)}</li>'
            for other in rest
        )
        html_parts.append(render_rest(items, len(rest)))
    return "\n".join(html_parts)


def collect_texts(trends, *news_lists):
    """용어를 찾을 글(트렌드 키워드, 기사 제목)을 모은다. 실패한 영역(None)은 건너뛴다."""
    texts = []
    for trend in trends or []:
        texts.append(trend["keyword"])
        texts.extend(article["news_title"] for article in trend["articles"])
    for news_list in news_lists:
        texts.extend(news["title"] for news in news_list or [])
    return texts


def find_terms(texts, pattern):
    """글에 나온 사전 용어를 처음 나온 순서대로, 중복 없이 돌려준다."""
    found = []
    for text in texts:
        for match in pattern.finditer(text):
            if match.group() not in found:
                found.append(match.group())
    return found


def pick_quiz(today_terms, glossary, rng, count=3):
    """문제 단어는 오늘 나온 용어에서 먼저 고르고, 모자라면 사전 전체에서 채운다.
    보기는 정답 풀이 1개와 다른 용어의 풀이 2개다."""
    terms = rng.sample(today_terms, min(count, len(today_terms)))
    terms += rng.sample([term for term in glossary if term not in terms], count - len(terms))
    questions = []
    for term in terms:
        wrong = rng.sample([other for other in glossary if other != term], 2)
        choices = [glossary[term]] + [glossary[other] for other in wrong]
        rng.shuffle(choices)
        questions.append({"term": term, "choices": choices, "answer": choices.index(glossary[term])})
    return questions


def render_quiz(questions):
    blocks = []
    for number, question in enumerate(questions, 1):
        buttons = "".join(
            f'<button type="button" class="choice" data-correct="{1 if index == question["answer"] else 0}">'
            f"{html.escape(choice)}</button>"
            for index, choice in enumerate(question["choices"])
        )
        # 한 번에 한 문제만 보여준다. 첫 문제 말고는 숨겨 두고, 풀면 나오는 "다음 문제"로 넘어간다
        hidden = " hidden" if number > 1 else ""
        next_button = (
            '<button type="button" class="next" hidden>다음 문제</button>' if number < len(questions) else ""
        )
        blocks.append(
            f'<div class="quiz"{hidden}><p class="step">{number} / {len(questions)}</p>'
            f'<p class="title">\'{html.escape(question["term"])}\'은(는) 무슨 뜻일까요?</p>'
            f'{buttons}<p class="result" hidden></p>{next_button}</div>'
        )
    return "\n".join(blocks)


def load_previous(today):
    """오늘보다 앞선 가장 최근 기록을 (날짜, 키워드 집합, 뉴스 제목 집합)으로 돌려준다. 기록이 없으면 None.
    2026-12-23 이전 기록에는 뉴스 제목이 없어서, 그때는 제목 자리에 None을 둔다(빈 집합이면 모든 뉴스가 NEW로 잘못 보인다)."""
    dates = sorted(
        path.stem for path in ARCHIVE_DIR.glob("*.json")
        if DATE_PATTERN.fullmatch(path.stem) and path.stem < today.isoformat()
    )
    if not dates:
        return None
    data = json.loads((ARCHIVE_DIR / f"{dates[-1]}.json").read_text(encoding="utf-8"))
    titles = set(data["titles"]) if "titles" in data else None
    return dates[-1], set(data["keywords"]), titles


def collect_titles(*news_lists):
    """어제와 비교하려고 보관할 뉴스 제목을 모은다. 구글 뉴스는 묶음 속 다른 언론사 제목까지 담는다."""
    titles = set()
    for news_list in news_lists:
        for news in news_list or []:
            titles.add(news["title"])
            # 긱뉴스 글에는 묶음(others)이 없다
            titles.update(other["title"] for other in news.get("others", []))
    return titles


def is_new(news, previous_titles):
    """하루가 지나면 같은 사건도 기사 제목이 바뀌어서, 기사 하나가 아니라 묶음 전체로 비교한다.
    묶음 속 제목 하나라도 지난 기록과 똑같으면 어제도 있던 이야기로 본다."""
    titles = {news["title"], *(other["title"] for other in news.get("others", []))}
    return titles.isdisjoint(previous_titles)


def new_badge(news, previous_titles):
    """지난 기록이 없거나 비교할 수 없으면(None) 아무 표시도 하지 않는다."""
    if previous_titles is None or not is_new(news, previous_titles):
        return ""
    return ' <span class="new">NEW</span>'


def save_archive(today, trends, titles, page):
    """오늘 키워드·뉴스 제목과 페이지를 날짜 이름으로 저장하고 보관 목록을 다시 만든다."""
    ARCHIVE_DIR.mkdir(exist_ok=True)
    record = {"keywords": [trend["keyword"] for trend in trends], "titles": sorted(titles)}
    (ARCHIVE_DIR / f"{today}.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    (ARCHIVE_DIR / f"{today}.html").write_text(page, encoding="utf-8")
    dates = sorted(
        (path.stem for path in ARCHIVE_DIR.glob("*.html") if DATE_PATTERN.fullmatch(path.stem)),
        reverse=True,
    )
    links = "\n".join(f'<li><a href="{date}.html">{date}</a></li>' for date in dates)
    (ARCHIVE_DIR / "index.html").write_text(ARCHIVE_INDEX_TEMPLATE.format(links=links), encoding="utf-8")
    # 페이지의 이전·다음 버튼이 읽는 날짜 목록. 파일로 연 페이지는 json을 읽지 못해 <script src>로 읽는 js로 둔다
    (ARCHIVE_DIR / "dates.js").write_text(f"var ARCHIVE_DATES = {json.dumps(dates)};\n", encoding="utf-8")


ARCHIVE_INDEX_TEMPLATE = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>지난 뉴스</title>
<style>
  body {{ margin: 0; background: #f5f5f2; color: #222; font-family: "Malgun Gothic", sans-serif; line-height: 1.8; }}
  main {{ max-width: 680px; margin: 0 auto; padding: 24px 16px 48px; }}
  a {{ color: #2b6cb0; }}
  @media (prefers-color-scheme: dark) {{
    body {{ background: #151719; color: #f1f3f5; }}
    a {{ color: #91caff; }}
  }}
</style>
</head>
<body>
<main>
  <h1>지난 뉴스</h1>
  <p><a href="../news.html">오늘 뉴스로 돌아가기</a></p>
  <ul>
{links}
  </ul>
</main>
</body>
</html>
"""


PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>오늘의 쉬운 뉴스</title>
<!-- 무료 글꼴(Pretendard, SIL OFL). 인터넷이 안 되면 맑은 고딕으로 보인다 -->
<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css">
<style>
  :root {{
    --bg: #f2f4f6; --surface: #fff; --text: #191f28; --muted: #6b7684; --line: #e5e8eb;
    --shadow: 0 2px 10px rgba(0,0,0,0.05); --accent: #4e5968; --tint: #eceff2;
  }}
  /* 영역마다 강조색(--accent)과 옅은 바탕색(--tint)을 정해 번호·제목 점·풀이 바탕에 쓴다 */
  #top {{ --accent: #3182f6; --tint: #e8f3ff; }}
  #economy {{ --accent: #0b8a5f; --tint: #e3f6ee; }}
  #nation {{ --accent: #6e48e6; --tint: #efeaff; }}
  #it {{ --accent: #d9600b; --tint: #fff0e4; }}
  #world {{ --accent: #0b7f9c; --tint: #e1f4f8; }}
  #ai {{ --accent: #c2367a; --tint: #fde8f1; }}
  #trends {{ --accent: #4e5968; --tint: #eceff2; }}
  #quiz {{ --accent: #b7791f; --tint: #fff4d6; }}

  body {{ margin: 0; background: var(--bg); color: var(--text); line-height: 1.6; word-break: keep-all;
         font-family: "Pretendard Variable", Pretendard, "Malgun Gothic", sans-serif; }}
  .wrap {{ max-width: 960px; margin: 0 auto; padding: 36px 20px 56px; }}
  a {{ color: inherit; text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}

  h1 {{ font-size: 1.9rem; font-weight: 800; letter-spacing: -0.03em; margin: 0; }}
  .made {{ color: var(--muted); margin: 4px 0 0; }}
  /* 지난 날짜 넘겨 보기: 앞뒤 기록이 없으면 그쪽 버튼은 숨겨 둔다 */
  .days {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 14px 0 0; font-size: 0.9rem; }}
  .days .today {{ font-weight: 700; padding: 6px 4px; }}
  .days a {{ padding: 6px 14px; border-radius: 999px; background: var(--surface); box-shadow: var(--shadow); color: var(--muted); font-weight: 600; }}
  .days a:hover {{ color: var(--text); text-decoration: none; }}
  section {{ margin-top: 36px; }}
  h2, h3 {{ display: flex; align-items: center; gap: 8px; font-size: 1.3rem; font-weight: 800; letter-spacing: -0.02em; margin: 0; }}
  h2::before, h3::before {{ content: ""; width: 10px; height: 10px; border-radius: 50%; background: var(--accent); }}
  .guide {{ color: var(--muted); font-size: 0.9rem; margin: 2px 0 12px 18px; }}

  .card {{ background: var(--surface); border-radius: 18px; padding: 20px; box-shadow: var(--shadow); overflow-wrap: anywhere; }}
  .rank {{ display: inline-block; margin: 0 0 8px; min-width: 26px; padding: 1px 8px; border-radius: 999px; text-align: center;
          font-size: 0.85rem; font-weight: 700; color: var(--accent); background: var(--tint); }}
  .title {{ margin: 0; font-size: 1.05rem; font-weight: 700; line-height: 1.5; }}
  .meta {{ margin: 6px 0 0; color: var(--muted); font-size: 0.82rem; font-weight: 400; }}
  .summary {{ margin: 8px 0 0; padding-left: 16px; font-size: 0.9rem; color: var(--muted); }}
  .term {{ border-bottom: 2px dotted var(--accent); cursor: pointer; }}
  .def {{ margin: 10px 0 0; padding: 10px 12px; background: var(--tint); border-radius: 12px; font-size: 0.9rem; }}
  .error {{ background: #fff0f0; color: #c62f2f; padding: 14px 18px; border-radius: 18px; margin: 0; }}
  .empty {{ background: var(--surface); color: var(--muted); padding: 14px 18px; border-radius: 18px; margin: 0; }}
  .new {{ font-size: 0.68rem; font-weight: 700; color: #fff; background: #f04452; border-radius: 6px; padding: 1px 5px; margin-left: 4px; vertical-align: middle; }}

  /* 제목에 나온 단어 풀이: 누르지 않아도 카드 밑에 펼쳐져 있다 */
  .defs {{ list-style: none; margin: 12px 0 0; padding: 12px 14px; background: var(--tint); border-radius: 12px; font-size: 0.9rem; }}
  .defs li + li {{ margin-top: 6px; }}
  .defs b {{ color: var(--accent); margin-right: 4px; }}

  /* 꼭 알 것 3개: 1위는 파란 큰 카드, 2·3위는 흰 카드 */
  .must {{ display: grid; gap: 12px; }}
  .must .lead {{ padding: 24px; }}
  .must .lead .title {{ font-size: 1.3rem; font-weight: 800; letter-spacing: -0.02em; line-height: 1.45; }}
  .must .lead:first-child {{ background: linear-gradient(135deg, #3182f6, #1b5fd1); color: #fff; }}
  .must .lead:first-child .rank {{ background: rgba(255,255,255,0.2); color: #fff; }}
  .must .lead:first-child .rank::after {{ content: "위 · 오늘 가장 큰 뉴스"; }}
  .must .lead:first-child .title {{ font-size: 1.55rem; }}
  .must .lead:first-child .meta {{ color: rgba(255,255,255,0.8); }}
  .must .lead:first-child .term {{ border-color: #fff; }}
  .must .lead:first-child .defs, .must .lead:first-child .def {{ background: rgba(255,255,255,0.16); color: #fff; }}
  .must .lead:first-child .defs b {{ color: #fff; }}

  /* 나머지는 "N개 더 보기"로 접어 둔다 */
  .rest {{ padding: 0; }}
  .rest > summary {{ cursor: pointer; padding: 14px 20px; font-size: 0.9rem; font-weight: 600; color: var(--accent); }}
  .rest ul {{ margin: 0; padding: 0 20px 6px 38px; }}
  .rest li {{ margin: 0 0 10px; font-size: 0.95rem; }}
  .rest .def {{ margin: 0 20px 16px; }}
  /* 다른 언론사 제목: 언론사마다 제목을 다르게 뽑아, 한 곳만 보면 그 시각만 보게 된다 */
  .others {{ margin: 12px 0 0; padding-top: 10px; border-top: 1px solid var(--line); }}
  .others summary {{ cursor: pointer; font-size: 0.85rem; font-weight: 600; color: var(--muted); }}
  .others ul {{ margin: 6px 0 0; padding-left: 18px; font-size: 0.92rem; }}
  .others li {{ margin: 4px 0; }}
  .must .lead:first-child .others {{ border-color: rgba(255,255,255,0.3); }}
  .must .lead:first-child .others summary, .must .lead:first-child .others .meta {{ color: rgba(255,255,255,0.85); }}
  .more {{ margin: 8px 0 0; }}
  .more summary {{ font-size: 0.85rem; color: var(--accent); cursor: pointer; }}
  .more ul {{ margin: 4px 0 0; padding-left: 18px; font-size: 0.9rem; }}
  .more li {{ margin: 4px 0; }}

  /* 분야별 1위(6칸): 넓은 화면은 3칸, 중간은 2칸, 좁은 화면은 한 줄 */
  .fields {{ display: grid; gap: 16px; }}
  @media (min-width: 760px) {{
    .fields {{ grid-template-columns: repeat(2, minmax(0, 1fr)); align-items: start; }}
  }}
  @media (min-width: 960px) {{
    .fields {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }}
  }}
  .field {{ margin: 0; }}
  .field h3 {{ font-size: 1.1rem; }}
  .field .guide {{ margin-bottom: 10px; }}
  .field > .card + .card {{ margin-top: 8px; }}
  .headword {{ margin: 0 0 6px; }}
  .keyword {{ font-size: 1.1rem; font-weight: 800; }}
  .traffic {{ font-size: 0.78rem; color: var(--muted); }}

  /* 퀴즈: 한 번에 한 문제 */
  .quiz {{ max-width: 560px; background: var(--surface); border-radius: 18px; padding: 20px; box-shadow: var(--shadow); }}
  .step {{ margin: 0 0 4px; font-size: 0.82rem; font-weight: 700; color: var(--accent); }}
  .quiz .title {{ font-size: 1.1rem; margin-bottom: 6px; }}
  .choice {{ display: block; width: 100%; text-align: left; font: inherit; font-size: 0.92rem; color: inherit; background: var(--bg);
            margin-top: 8px; padding: 12px 14px; border: 2px solid transparent; border-radius: 12px; cursor: pointer; }}
  .choice:hover:enabled {{ border-color: var(--line); }}
  .choice.right {{ background: #e3f6ee; border-color: #0b8a5f; }}
  .choice.wrong {{ background: #fff0f0; border-color: #e5484d; }}
  .result {{ margin: 12px 0 0; font-weight: 700; }}
  .next {{ margin-top: 12px; font: inherit; font-weight: 700; color: #fff; background: var(--accent); border: 0; border-radius: 12px;
          padding: 10px 18px; cursor: pointer; }}

  footer {{ margin-top: 40px; color: var(--muted); font-size: 0.82rem; }}
  footer a {{ text-decoration: underline; }}

  @media (prefers-color-scheme: dark) {{
    :root {{ --bg: #111316; --surface: #1d2025; --text: #eceff1; --muted: #a3abb5; --line: #30353b; --shadow: none; }}
    #top {{ --accent: #6aa6ff; --tint: #1b2d47; }}
    #economy {{ --accent: #4fd1a1; --tint: #15322a; }}
    #nation {{ --accent: #a993ff; --tint: #29224a; }}
    #it {{ --accent: #ffa260; --tint: #3a2616; }}
    #world {{ --accent: #5cc8e6; --tint: #12313a; }}
    #ai {{ --accent: #ff8cc0; --tint: #3d1a2b; }}
    #trends {{ --accent: #b5bec9; --tint: #2a2f36; }}
    #quiz {{ --accent: #f2c14e; --tint: #3a3015; }}
    .must .lead:first-child {{ background: linear-gradient(135deg, #2a6fd6, #1a4ea3); }}
    .choice.right {{ background: #15322a; border-color: #4fd1a1; }}
    .choice.wrong {{ background: #3d1d20; border-color: #ff8a8f; }}
    .next {{ color: #111316; }}
    .error {{ background: #3d1d20; color: #ffb4b4; }}
  }}
</style>
</head>
<body>
<main class="wrap">
  <h1>오늘의 쉬운 뉴스</h1>
  <p class="made">{made_at} 기준 · 이것만 보면 오늘은 끝이에요</p>
  <nav class="days" data-date="{page_date}" data-base="{archive_base}">
    <a class="days-prev" hidden></a><span class="today">{page_date}</span><a class="days-next" hidden></a>{home_link}
  </nav>

  <section id="top">
  <h2>오늘 꼭 알 것 3가지</h2>
  <p class="guide">여러 언론사가 함께 다룬 큰 뉴스예요. 어려운 단어 풀이와, 같은 일을 다른 언론사는 어떤 제목으로 썼는지 붙여 뒀어요.</p>
  {news_note}
  <div class="must">{top_news_html}</div>
  </section>

  <section>
  <h2>분야별 1위</h2>
  <p class="guide">분야마다 하나씩만 보여줘요. 더 궁금하면 "더 보기"를 눌러요.</p>
  <div class="fields">
    <div class="field" id="economy"><h3>경제</h3><p class="guide">돈·물가·주식·부동산처럼 지갑과 이어지는 뉴스</p>{economy_html}</div>
    <div class="field" id="nation"><h3>정치·사회</h3><p class="guide">국회·정부·법원 소식이 대부분이에요</p>{nation_html}</div>
    <div class="field" id="world"><h3>세계</h3><p class="guide">전쟁·외교·다른 나라 정책처럼 우리에게도 영향이 오는 해외 소식</p>{world_html}</div>
    <div class="field" id="ai"><h3>AI</h3><p class="guide">구글 뉴스 과학·기술 분야에서 AI 이야기만 골랐어요</p>{ai_html}</div>
    <div class="field" id="it"><h3>IT·개발</h3><p class="guide">긱뉴스 최신 글과 요약</p>{geeknews_html}</div>
    <div class="field" id="trends"><h3>많이 찾은 것</h3><p class="guide">구글 검색이 갑자기 늘어난 키워드. 가볍게 보면 돼요</p>{new_note}{trends_html}</div>
  </div>
  </section>

  <section id="quiz">
  <h2>오늘의 단어 퀴즈</h2>
  <p class="guide">오늘 뉴스에 나온 단어예요. 뜻이 맞는 보기를 눌러 보세요.</p>
  {quiz_html}
  </section>
  <footer>출처: 구글 트렌드(한국), 구글 뉴스(한국판), 긱뉴스 · 어떤 기사를 보여줄지는 구글 뉴스가 고른 순서를 따라요 · 용어 풀이 {term_count}개{archive_link}</footer>
</main>
<script src="{archive_base}dates.js"></script>
<script>
  // 보관한 날짜 목록(dates.js)에서 이 페이지 바로 앞뒤 날짜를 찾아 이전·다음 버튼을 단다.
  // 목록이 없으면(아직 보관한 적이 없거나 못 읽음) 날짜만 보이고 버튼은 숨긴 채로 둔다
  (function () {{
    if (typeof ARCHIVE_DATES === "undefined") return;
    var nav = document.querySelector(".days");
    var day = nav.dataset.date;
    // 목록은 최신 순서라, 앞 기록은 더 이른 날짜 중 첫 번째, 뒤 기록은 더 늦은 날짜 중 마지막이다
    var older = ARCHIVE_DATES.filter(function (d) {{ return d < day; }});
    var newer = ARCHIVE_DATES.filter(function (d) {{ return d > day; }});
    function link(selector, target, label) {{
      if (!target) return;
      var a = nav.querySelector(selector);
      a.href = nav.dataset.base + target + ".html";
      a.textContent = label.replace("D", target.slice(5).replace("-", "/"));
      a.hidden = false;
    }}
    // 퀴즈의 "다음 문제" 버튼이 .next라서, 이름이 겹치지 않게 days- 를 붙였다
    link(".days-prev", older[0], "‹ 이전 D");
    link(".days-next", newer[newer.length - 1], "다음 D ›");
  }})();
</script>
<script>
  // 보기를 누르면 그 문제의 보기를 모두 잠그고, 정답은 초록색·고른 오답은 빨간색으로 보여준다
  document.addEventListener("click", function (event) {{
    var choice = event.target.closest(".choice");
    if (!choice) return;
    var quiz = choice.closest(".quiz");
    quiz.querySelectorAll(".choice").forEach(function (button) {{
      button.disabled = true;
      if (button.dataset.correct === "1") button.classList.add("right");
    }});
    var correct = choice.dataset.correct === "1";
    if (!correct) choice.classList.add("wrong");
    var result = quiz.querySelector(".result");
    var next = quiz.querySelector(".next");
    result.textContent = (correct ? "정답이에요!" : "아쉬워요. 초록색 보기가 정답이에요.") + (next ? "" : " 오늘 퀴즈 끝!");
    result.hidden = false;
    if (next) next.hidden = false;
  }});
  // "다음 문제"를 누르면 지금 문제를 숨기고 다음 문제를 보여준다
  document.addEventListener("click", function (event) {{
    var next = event.target.closest(".next");
    if (!next) return;
    var quiz = next.closest(".quiz");
    var following = quiz.nextElementSibling;
    quiz.hidden = true;
    following.hidden = false;
    following.querySelector(".choice").focus();
  }});
</script>
<script>
  // 단어를 누르면 같은 카드 아래에 풀이를 보여주고, 같은 단어를 다시 누르면 닫는다
  document.addEventListener("click", function (event) {{
    var term = event.target.closest(".term");
    if (!term) return;
    // 단어는 제목 링크 안에 있어서, 막지 않으면 풀이 대신 기사가 열린다
    event.preventDefault();
    var box = term.closest(".card").querySelector(".def");
    var text = term.dataset.term + ": " + term.dataset.def;
    if (!box.hidden && box.textContent === text) {{
      box.hidden = true;
      return;
    }}
    box.textContent = text;
    box.hidden = false;
  }});
  // 단어는 span이라 키보드로 누를 수 없으므로, Enter·Space를 누르면 클릭처럼 동작하게 한다
  document.addEventListener("keydown", function (event) {{
    if (!event.target.classList.contains("term")) return;
    if (event.key !== "Enter" && event.key !== " ") return;
    event.preventDefault();
    event.target.click();
  }});
</script>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description="오늘의 쉬운 뉴스 페이지를 만듭니다.")
    parser.add_argument("--no-open", action="store_true", help="브라우저를 열지 않고 파일만 만듭니다.")
    args = parser.parse_args()

    # 용어 사전은 필수 파일이라, 없거나 깨졌으면 조용히 넘어가지 않고 여기서 멈춘다
    glossary = json.loads(GLOSSARY_PATH.read_text(encoding="utf-8"))
    pattern = build_term_pattern(glossary)

    now = datetime.now(KST)
    today = now.date()
    trends, trends_error = load_section(load_trends)
    top_news, top_news_error = load_section(load_top_news)
    economy, economy_error = load_section(lambda: load_top_news(ECONOMY_URL, SECTION_COUNT))
    nation, nation_error = load_section(lambda: load_top_news(NATION_URL, SECTION_COUNT))
    world, world_error = load_section(lambda: load_top_news(WORLD_URL, SECTION_COUNT))
    ai, ai_error = load_section(lambda: load_top_news(TECH_URL, SECTION_COUNT, AI_PATTERN))
    geeknews, geeknews_error = load_section(load_geeknews)
    errors = [trends_error, top_news_error, economy_error, nation_error, world_error, ai_error, geeknews_error]
    if all(errors):
        # 보여줄 뉴스가 하나도 없으면 먼저 만든 페이지를 오류 문구로 덮어쓰지 않고 실패로 끝낸다
        reasons = "\n".join(dict.fromkeys(errors))
        sys.exit(f"모든 영역을 가져오지 못해 페이지를 새로 만들지 않았습니다.\n{reasons}")
    previous, previous_error = load_section(lambda: load_previous(today))

    new_keywords = set()
    new_note = ""
    news_note = ""
    previous_titles = None
    if previous_error:
        new_note = f'<p class="guide">지난 기록을 읽지 못해 NEW 표시는 건너뛰었어요: {html.escape(previous_error)}</p>'
        news_note = new_note
    elif previous:
        previous_date, previous_keywords, titles = previous
        if trends:
            new_keywords = {trend["keyword"] for trend in trends} - previous_keywords
            new_note = f'<p class="guide">NEW는 지난 기록({previous_date})에는 없던 키워드예요.</p>'
        if titles is None:
            news_note = f'<p class="guide">지난 기록({previous_date})에는 뉴스 제목이 없어, 뉴스 NEW 표시는 다음 기록부터 해요.</p>'
        else:
            previous_titles = titles
            if top_news:
                must = top_news[:MUST_COUNT]
                fresh = sum(is_new(news, titles) for news in must)
                news_note = (
                    f'<p class="guide">지난 기록({previous_date})과 비교하면 {len(must)}개 중 {fresh}개가 새로 올라왔어요. '
                    f'NEW는 지난 기록에 없던 뉴스예요.</p>'
                )

    news_lists = (top_news, economy, nation, world, ai, geeknews)
    today_terms = find_terms(collect_texts(trends, *news_lists), pattern)
    # 같은 날은 몇 번을 실행해도 같은 퀴즈가 나오도록 날짜로 무작위 순서를 고정한다
    questions = pick_quiz(today_terms, glossary, random.Random(today.isoformat()))
    page_values = {
        "term_count": len(glossary),
        "made_at": now.strftime("%Y년 %m월 %d일 %H:%M"),
        "page_date": today.isoformat(),
        "new_note": new_note,
        "news_note": news_note,
        "trends_html": render_trends(trends, trends_error, glossary, pattern, new_keywords),
        "top_news_html": render_top_news(top_news, top_news_error, glossary, pattern, previous_titles=previous_titles),
        "economy_html": render_top_news(
            economy, economy_error, glossary, pattern, lead=1, open_others=False, previous_titles=previous_titles
        ),
        "nation_html": render_top_news(
            nation, nation_error, glossary, pattern, lead=1, open_others=False, previous_titles=previous_titles
        ),
        "world_html": render_top_news(
            world, world_error, glossary, pattern, lead=1, open_others=False, previous_titles=previous_titles
        ),
        "ai_html": render_top_news(
            ai, ai_error, glossary, pattern, lead=1, open_others=False, previous_titles=previous_titles,
            empty_text="오늘 구글 과학·기술 뉴스에는 AI 기사가 없어요.",
        ),
        "geeknews_html": render_geeknews(geeknews, geeknews_error, glossary, pattern, previous_titles=previous_titles),
        "quiz_html": render_quiz(questions),
    }

    # 실패한 결과로 그날 보관본과 키워드 기록을 덮어쓰지 않도록, 모든 영역이 성공했을 때만 보관한다
    if any(errors):
        archive_message = "건너뜀 (가져오기 실패)"
    else:
        save_archive(today, trends, collect_titles(*news_lists), PAGE_TEMPLATE.format(
            archive_link=' · <a href="index.html">지난 뉴스 보기</a>', archive_base="",
            # 지난 날짜로 넘겨 본 뒤 오늘 페이지로 돌아오는 길. 보관 페이지에만 붙인다
            home_link='<a class="home" href="../news.html">오늘 뉴스 →</a>', **page_values))
        archive_message = str(ARCHIVE_DIR / f"{today}.html")

    has_archive = (ARCHIVE_DIR / "index.html").exists()
    page = PAGE_TEMPLATE.format(
        archive_link=' · <a href="archive/index.html">지난 뉴스 보기</a>' if has_archive else "",
        archive_base="archive/",
        home_link="",
        **page_values,
    )
    OUTPUT_PATH.write_text(page, encoding="utf-8")

    print(f"트렌드: {'실패 - ' + trends_error if trends_error else f'{len(trends)}개'}")
    print(f"주요 뉴스: {'실패 - ' + top_news_error if top_news_error else f'{len(top_news)}개'}")
    print(f"경제: {'실패 - ' + economy_error if economy_error else f'{len(economy)}개'}")
    print(f"정치·사회: {'실패 - ' + nation_error if nation_error else f'{len(nation)}개'}")
    print(f"세계: {'실패 - ' + world_error if world_error else f'{len(world)}개'}")
    print(f"AI: {'실패 - ' + ai_error if ai_error else f'{len(ai)}개'}")
    print(f"IT·개발: {'실패 - ' + geeknews_error if geeknews_error else f'{len(geeknews)}개'}")
    print(f"NEW 키워드: {len(new_keywords)}개" + (f" (지난 기록 읽기 실패 - {previous_error})" if previous_error else ""))
    print(f"저장: {OUTPUT_PATH}")
    print(f"보관: {archive_message}")
    if not args.no_open:
        webbrowser.open(OUTPUT_PATH.as_uri())


if __name__ == "__main__":
    main()
