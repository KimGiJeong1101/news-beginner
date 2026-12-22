"""오늘의 쉬운 뉴스: 구글 트렌드·구글 뉴스·긱뉴스 RSS를 모아 news.html로 만들고 브라우저로 연다."""

import argparse
import html
import json
import random
import re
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
# 긱뉴스: 개발·IT 소식마다 한국어 요약이 붙어 있어 AI 없이도 내용을 짧게 보여줄 수 있다
GEEKNEWS_URL = "https://news.hada.io/rss/news"
ATOM_NS = "{http://www.w3.org/2005/Atom}"

ITEM_COUNT = 5
SECTION_COUNT = 3
SUMMARY_LINES = 2
KST = timezone(timedelta(hours=9))


def fetch_xml(url):
    # 기본 User-Agent로 요청하면 거절하는 경우가 있어 일반 브라우저 값으로 보낸다
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return ET.fromstring(response.read())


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


def load_top_news(url=TOP_NEWS_URL, count=ITEM_COUNT):
    """구글 뉴스 RSS를 읽는다. 주요 뉴스와 분야별(경제·대한민국) 뉴스가 같은 형식이라 함께 쓴다."""
    root = fetch_xml(url)
    news_list = []
    for item in root.iter("item"):
        source = item.findtext("source", "")
        title = item.findtext("title", "")
        # 제목이 "기사 제목 - 언론사" 형태로 와서 끝의 언론사 이름을 뗀다
        suffix = f" - {source}"
        if source and title.endswith(suffix):
            title = title[: -len(suffix)]
        # description에 같은 사건을 다룬 기사 목록(<li>)이 들어 있어, 그 수를 "다룬 언론사 수"로 쓴다
        outlet_count = max(item.findtext("description", "").count("<li>"), 1)
        news_list.append({
            "title": title,
            "source": source,
            "url": item.findtext("link", ""),
            "outlet_count": outlet_count,
            "time": to_kst_text(item.findtext("pubDate", "")),
        })
        if len(news_list) == count:
            break
    if not news_list:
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
    if urlparse(url).scheme not in ("http", "https"):
        return ""
    return f'<a href="{html.escape(url)}" target="_blank" rel="noopener">{label}</a>'


def render_title(url, title, glossary, pattern):
    """제목을 누르면 기사가 열리게 한다. 쓸 수 없는 주소면 제목만 글자로 둔다."""
    marked = mark_terms(title, glossary, pattern)
    return render_link(url, marked) or marked


def render_trends(trends, error, glossary, pattern, new_keywords):
    if error:
        return f'<p class="error">가져오기 실패: {html.escape(error)}</p>'
    cards = []
    for rank, trend in enumerate(trends, 1):
        if trend["articles"]:
            first = trend["articles"][0]
            news_html = (
                f'<p class="title">{render_title(first["news_url"], first["news_title"], glossary, pattern)}</p>'
                f'<p class="meta">{html.escape(first["news_source"])}</p>'
            )
            others = trend["articles"][1:]
            if others:
                # 카드마다 기사가 3개씩 보이면 화면이 빽빽해져, 대표 기사만 보이고 나머지는 접어 둔다
                items = "".join(
                    f'<li>{render_title(article["news_url"], article["news_title"], glossary, pattern)}'
                    f' <span class="meta">{html.escape(article["news_source"])}</span></li>'
                    for article in others
                )
                news_html += (
                    f'<details class="more"><summary>관련 기사 {len(others)}개 더</summary>'
                    f'<ul>{items}</ul></details>'
                )
        else:
            news_html = '<p class="meta">관련 기사 없음</p>'
        new_badge = ' <span class="new">NEW</span>' if trend["keyword"] in new_keywords else ""
        cards.append(
            f'<article class="card"><p class="rank">{rank}</p><div>'
            f'<h3>{mark_terms(trend["keyword"], glossary, pattern)}{new_badge}'
            f' <span class="traffic">검색 {html.escape(trend["traffic"])}</span></h3>'
            f'{news_html}<p class="def" hidden></p></div></article>'
        )
    return "\n".join(cards)


def render_top_news(news_list, error, glossary, pattern):
    if error:
        return f'<p class="error">가져오기 실패: {html.escape(error)}</p>'
    cards = []
    for rank, news in enumerate(news_list, 1):
        meta = [html.escape(news["source"])]
        # 구글은 묶음 기사를 최대 5개까지만 줘서 5곳이면 정확한 수를 모르고, 거의 모든 기사가 5곳이라
        # 늘 같은 문구만 반복된다. 그래서 5곳보다 적을 때만 수를 보여준다
        if news["outlet_count"] < 5:
            meta.append(f'언론사 {news["outlet_count"]}곳이 다룸')
        if news["time"]:
            meta.append(html.escape(news["time"]))
        cards.append(
            f'<article class="card"><p class="rank">{rank}</p><div>'
            f'<p class="title">{render_title(news["url"], news["title"], glossary, pattern)}</p>'
            f'<p class="meta">{" · ".join(meta)}</p>'
            f'<p class="def" hidden></p></div></article>'
        )
    return "\n".join(cards)


def render_geeknews(posts, error, glossary, pattern):
    if error:
        return f'<p class="error">가져오기 실패: {html.escape(error)}</p>'
    cards = []
    for rank, post in enumerate(posts, 1):
        lines = "".join(f"<li>{html.escape(line)}</li>" for line in post["summary"])
        summary = f'<ul class="summary">{lines}</ul>' if lines else ""
        cards.append(
            f'<article class="card"><p class="rank">{rank}</p><div>'
            f'<p class="title">{render_title(post["url"], post["title"], glossary, pattern)}</p>'
            f"{summary}"
            f'<p class="meta">긱뉴스{" · " + html.escape(post["time"]) if post["time"] else ""}</p>'
            f'<p class="def" hidden></p></div></article>'
        )
    return "\n".join(cards)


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


def render_words(terms, glossary, fetched):
    if not fetched:
        return '<p class="error">기사를 가져오지 못해 오늘 나온 단어를 모을 수 없어요.</p>'
    if not terms:
        return '<p class="guide">오늘 기사 제목에는 사전에 있는 단어가 없어요.</p>'
    items = "".join(
        f"<li><b>{html.escape(term)}</b>: {html.escape(glossary[term])}</li>" for term in terms
    )
    return f'<ul class="words">{items}</ul>'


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
        blocks.append(
            f'<div class="quiz"><p class="title">{number}. \'{html.escape(question["term"])}\'은(는) 무슨 뜻일까요?</p>'
            f'{buttons}<p class="result" hidden></p></div>'
        )
    return "\n".join(blocks)


def load_previous_keywords(today):
    """오늘보다 앞선 가장 최근 기록을 (날짜, 키워드 집합)으로 돌려준다. 기록이 없으면 None."""
    dates = sorted(
        path.stem for path in ARCHIVE_DIR.glob("*.json")
        if DATE_PATTERN.fullmatch(path.stem) and path.stem < today.isoformat()
    )
    if not dates:
        return None
    data = json.loads((ARCHIVE_DIR / f"{dates[-1]}.json").read_text(encoding="utf-8"))
    return dates[-1], set(data["keywords"])


def save_archive(today, trends, page):
    """오늘 키워드와 페이지를 날짜 이름으로 저장하고 보관 목록을 다시 만든다."""
    ARCHIVE_DIR.mkdir(exist_ok=True)
    keywords = {"keywords": [trend["keyword"] for trend in trends]}
    (ARCHIVE_DIR / f"{today}.json").write_text(json.dumps(keywords, ensure_ascii=False), encoding="utf-8")
    (ARCHIVE_DIR / f"{today}.html").write_text(page, encoding="utf-8")
    dates = sorted(
        (path.stem for path in ARCHIVE_DIR.glob("*.html") if DATE_PATTERN.fullmatch(path.stem)),
        reverse=True,
    )
    links = "\n".join(f'<li><a href="{date}.html">{date}</a></li>' for date in dates)
    (ARCHIVE_DIR / "index.html").write_text(ARCHIVE_INDEX_TEMPLATE.format(links=links), encoding="utf-8")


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
<style>
  body {{ margin: 0; background: #eef1f5; color: #1f2933; font-family: "Malgun Gothic", sans-serif; line-height: 1.6; word-break: keep-all; }}
  .wrap {{ max-width: 1200px; margin: 0 auto; padding-left: 20px; padding-right: 20px; }}
  .masthead {{ background: #1e2a3a; color: #fff; }}
  .masthead .wrap {{ padding-top: 22px; padding-bottom: 16px; }}
  main {{ padding-top: 20px; padding-bottom: 48px; }}
  h1 {{ font-size: 1.7rem; margin: 0; }}
  h2 {{ font-size: 1.1rem; margin: 0; }}
  h3 {{ font-size: 1.05rem; margin: 0 0 4px; }}
  .made {{ color: #b8c4d4; margin: 2px 0 0; font-size: 0.9rem; }}
  .guide {{ color: #666; font-size: 0.85rem; margin: 0 0 4px; }}
  /* 넓은 화면은 뉴스 본문과 단어·퀴즈 사이드바로 나눈다. 영역마다 길이가 날마다 달라
     여러 칸 격자로 놓으면 짧은 칸 아래가 비어서, 뉴스는 본문 한 칸에 세로로 이어 둔다 */
  .board, .feed, .side, .pair {{ display: grid; gap: 16px; align-items: start; }}
  .panel {{ background: #fff; border-radius: 12px; border-top: 4px solid var(--bar); box-shadow: 0 1px 3px rgba(0,0,0,0.06); padding: 14px 18px 10px; min-width: 0; }}
  .panel > summary {{ margin-bottom: 4px; }}
  .card {{ display: flex; gap: 12px; padding: 12px 0; border-top: 1px solid #e6e9ee; }}
  .card > div {{ min-width: 0; overflow-wrap: anywhere; }}
  .rank {{ margin: 0; font-weight: bold; color: var(--bar); font-size: 1.15rem; min-width: 1.2em; }}
  /* 주요 뉴스 1위는 오늘 가장 먼저 볼 기사라 크게 보여준다 */
  #top .card:first-of-type .title {{ font-size: 1.3rem; font-weight: bold; line-height: 1.45; }}
  #top .card:first-of-type .rank {{ font-size: 1.8rem; line-height: 1.2; }}
  .title {{ margin: 0; }}
  .meta {{ margin: 4px 0 0; color: #595959; font-size: 0.85rem; }}
  .traffic {{ font-size: 0.8rem; font-weight: normal; color: #c05621; }}
  .term {{ border-bottom: 2px dotted #2b6cb0; cursor: pointer; }}
  .title a, .more a {{ color: inherit; text-decoration: none; }}
  .title a:hover, .more a:hover {{ text-decoration: underline; }}
  .more {{ margin: 6px 0 0; }}
  .more summary {{ font-size: 0.85rem; color: #2b6cb0; }}
  .more ul {{ margin: 4px 0 0; padding-left: 18px; font-size: 0.9rem; }}
  .more li {{ margin: 4px 0; }}
  .def {{ margin: 8px 0 0; padding: 8px 10px; background: #ebf4ff; border-radius: 6px; font-size: 0.9rem; }}
  .error {{ background: #fff5f5; color: #c53030; padding: 12px 16px; border-radius: 10px; }}
  a {{ color: #2b6cb0; }}
  .new {{ font-size: 0.7rem; font-weight: bold; color: #fff; background: #c53030; border-radius: 4px; padding: 1px 5px; vertical-align: middle; }}
  .words {{ margin: 0; padding: 4px 0 4px 18px; font-size: 0.92rem; }}
  .words li {{ margin: 6px 0; }}
  .quiz {{ padding: 12px 0; border-top: 1px solid #e6e9ee; }}
  .choice {{ display: block; width: 100%; text-align: left; font: inherit; font-size: 0.9rem; color: inherit; background: #fff; margin-top: 6px; padding: 8px 10px; border: 1px solid #cbd5e0; border-radius: 6px; cursor: pointer; }}
  .choice.right {{ background: #f0fff4; border-color: #2f855a; }}
  .choice.wrong {{ background: #fff5f5; border-color: #c53030; }}
  .result {{ margin: 8px 0 0; font-weight: bold; }}
  footer {{ margin-top: 24px; }}
  .toc {{ display: flex; flex-wrap: wrap; gap: 6px; margin: 14px 0 0; }}
  .toc a {{ font-size: 0.85rem; text-decoration: none; padding: 4px 12px; border-radius: 999px; background: rgba(255,255,255,0.12); color: #fff; }}
  .toc a:hover {{ background: rgba(255,255,255,0.25); }}
  summary {{ cursor: pointer; }}
  summary h2 {{ display: inline; }}
  /* 영역마다 위쪽 띠와 순위 숫자 색을 달리해 지금 어느 영역을 보는지 알 수 있게 한다 */
  #top {{ --bar: #2b6cb0; }}
  #economy {{ --bar: #2f855a; }}
  #nation {{ --bar: #6b46c1; }}
  #it {{ --bar: #dd6b20; }}
  #trends {{ --bar: #718096; }}
  #words {{ --bar: #319795; }}
  #quiz {{ --bar: #d69e2e; }}
  .summary {{ margin: 4px 0 0; padding-left: 18px; font-size: 0.88rem; color: #444; }}
  /* 좁은 화면은 HTML 순서대로 한 줄로 쌓이고, 중간 폭부터 경제·정치를 나란히 둔다.
     둘 다 기사 수가 같아 높이가 비슷하므로, 여기서는 높이를 맞춰 아래 끝을 가지런히 한다 */
  @media (min-width: 760px) {{
    .pair {{ grid-template-columns: repeat(2, minmax(0, 1fr)); align-items: stretch; }}
  }}
  /* 사이드바는 스크롤해도 화면에 붙어 따라오게 하고, 화면보다 길면 사이드바 안에서 스크롤한다 */
  @media (min-width: 1100px) {{
    .board {{ grid-template-columns: minmax(0, 1fr) 340px; }}
    .side {{ position: sticky; top: 16px; max-height: calc(100vh - 32px); overflow-y: auto; }}
  }}
  @media (prefers-color-scheme: dark) {{
    .masthead {{ background: #0f1620; }}
    .more summary {{ color: #91caff; }}
    .summary {{ color: #d5dbe1; }}
    body {{ background: #151719; color: #f1f3f5; }}
    .panel {{ background: #23272b; }}
    .card, .quiz {{ border-color: #343a40; }}
    .choice {{ background: #2d3238; border-color: #4a5560; }}
    .choice.right {{ background: #1c3d2a; border-color: #68d391; }}
    .choice.wrong {{ background: #441e24; border-color: #fc8181; }}
    .made, .guide, .meta {{ color: #c0c7cf; }}
    .rank, a {{ color: #91caff; }}
    .term {{ border-color: #91caff; }}
    .traffic {{ color: #ffb780; }}
    .def {{ background: #193753; }}
    .error {{ background: #441e24; color: #ffb4b4; }}
  }}
</style>
</head>
<body>
<header class="masthead"><div class="wrap">
  <h1>오늘의 쉬운 뉴스</h1>
  <p class="made">{made_at} 기준</p>

  <nav class="toc">
    <a href="#top">주요 뉴스</a><a href="#economy">경제</a><a href="#nation">정치·사회</a><a href="#it">IT·개발</a><a href="#trends">많이 찾은 것</a><a href="#words">오늘의 단어</a><a href="#quiz">퀴즈</a>
  </nav>
</div></header>
<main class="wrap">
  <div class="board">
  <div class="feed">
  <details open class="panel" id="top"><summary><h2>알아 두면 좋은 주요 뉴스</h2></summary>
  <p class="guide">여러 언론사가 함께 다룬 큰 뉴스예요. 제목을 누르면 기사가, 점선 밑줄 단어를 누르면 뜻이 나와요.</p>
  {top_news_html}
  </details>

  <div class="pair">
  <details open class="panel" id="economy"><summary><h2>경제</h2></summary>
  <p class="guide">돈·물가·주식·부동산처럼 지갑과 이어지는 뉴스예요.</p>
  {economy_html}
  </details>

  <details open class="panel" id="nation"><summary><h2>정치·사회</h2></summary>
  <p class="guide">국회·정부·법원 소식이 대부분이에요. 사회 뉴스도 조금 섞여요.</p>
  {nation_html}
  </details>
  </div>

  <details open class="panel" id="it"><summary><h2>IT·개발 동향</h2></summary>
  <p class="guide">긱뉴스 최신 글이에요. 요약만 읽어도 흐름을 알 수 있어요.</p>
  {geeknews_html}
  </details>

  <details open class="panel" id="trends"><summary><h2>오늘 사람들이 많이 찾은 것</h2></summary>
  <p class="guide">구글에서 검색이 갑자기 늘어난 키워드예요. 연예·스포츠가 많아 가볍게 보면 돼요.</p>
  {new_note}
  {trends_html}
  </details>
  </div>

  <aside class="side">
  <details open class="panel" id="words"><summary><h2>오늘 기사에 나온 단어</h2></summary>
  <p class="guide">뉴스를 다 안 읽어도 단어 뜻만 알아 두면 돼요.</p>
  {words_html}
  </details>

  <details open class="panel" id="quiz"><summary><h2>오늘의 단어 퀴즈</h2></summary>
  <p class="guide">뜻이 맞는 보기를 눌러 보세요.</p>
  {quiz_html}
  </details>
  </aside>
  </div>
  <footer class="meta">출처: 구글 트렌드(한국), 구글 뉴스(한국판), 긱뉴스 · 용어 풀이 {term_count}개{archive_link}</footer>
</main>
<script>
  // 접혀 있는 섹션으로 목차 이동을 하면 아무것도 안 보이므로, 이동하면서 펼친다
  document.querySelectorAll(".toc a").forEach(function (link) {{
    link.addEventListener("click", function () {{
      document.querySelector(link.getAttribute("href")).open = true;
    }});
  }});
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
    result.textContent = correct ? "정답이에요!" : "아쉬워요. 초록색 보기가 정답이에요.";
    result.hidden = false;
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
    geeknews, geeknews_error = load_section(load_geeknews)
    previous, previous_error = load_section(lambda: load_previous_keywords(today))

    new_keywords = set()
    new_note = ""
    if previous_error:
        new_note = f'<p class="guide">지난 기록을 읽지 못해 NEW 표시는 건너뛰었어요: {html.escape(previous_error)}</p>'
    elif previous and trends:
        previous_date, previous_keywords = previous
        new_keywords = {trend["keyword"] for trend in trends} - previous_keywords
        new_note = f'<p class="guide">NEW는 지난 기록({previous_date})에는 없던 키워드예요.</p>'

    news_lists = (top_news, economy, nation, geeknews)
    today_terms = find_terms(collect_texts(trends, *news_lists), pattern)
    # 같은 날은 몇 번을 실행해도 같은 퀴즈가 나오도록 날짜로 무작위 순서를 고정한다
    questions = pick_quiz(today_terms, glossary, random.Random(today.isoformat()))
    page_values = {
        "term_count": len(glossary),
        "made_at": now.strftime("%Y년 %m월 %d일 %H:%M"),
        "new_note": new_note,
        "trends_html": render_trends(trends, trends_error, glossary, pattern, new_keywords),
        "top_news_html": render_top_news(top_news, top_news_error, glossary, pattern),
        "economy_html": render_top_news(economy, economy_error, glossary, pattern),
        "nation_html": render_top_news(nation, nation_error, glossary, pattern),
        "geeknews_html": render_geeknews(geeknews, geeknews_error, glossary, pattern),
        "words_html": render_words(
            today_terms, glossary, trends is not None or any(news is not None for news in news_lists)
        ),
        "quiz_html": render_quiz(questions),
    }

    # 실패한 결과로 그날 보관본과 키워드 기록을 덮어쓰지 않도록, 모든 영역이 성공했을 때만 보관한다
    errors = [trends_error, top_news_error, economy_error, nation_error, geeknews_error]
    if any(errors):
        archive_message = "건너뜀 (가져오기 실패)"
    else:
        save_archive(today, trends, PAGE_TEMPLATE.format(
            archive_link=' · <a href="index.html">지난 뉴스 보기</a>', **page_values))
        archive_message = str(ARCHIVE_DIR / f"{today}.html")

    has_archive = (ARCHIVE_DIR / "index.html").exists()
    page = PAGE_TEMPLATE.format(
        archive_link=' · <a href="archive/index.html">지난 뉴스 보기</a>' if has_archive else "",
        **page_values,
    )
    OUTPUT_PATH.write_text(page, encoding="utf-8")

    print(f"트렌드: {'실패 - ' + trends_error if trends_error else f'{len(trends)}개'}")
    print(f"주요 뉴스: {'실패 - ' + top_news_error if top_news_error else f'{len(top_news)}개'}")
    print(f"경제: {'실패 - ' + economy_error if economy_error else f'{len(economy)}개'}")
    print(f"정치·사회: {'실패 - ' + nation_error if nation_error else f'{len(nation)}개'}")
    print(f"IT·개발: {'실패 - ' + geeknews_error if geeknews_error else f'{len(geeknews)}개'}")
    print(f"NEW 키워드: {len(new_keywords)}개" + (f" (지난 기록 읽기 실패 - {previous_error})" if previous_error else ""))
    print(f"저장: {OUTPUT_PATH}")
    print(f"보관: {archive_message}")
    if not args.no_open:
        webbrowser.open(OUTPUT_PATH.as_uri())


if __name__ == "__main__":
    main()
