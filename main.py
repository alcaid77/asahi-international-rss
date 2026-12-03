
import re
import time
import logging
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from dateutil import parser as date_parser
from feedgen.feed import FeedGenerator
from playwright.sync_api import sync_playwright

CATEGORY_URL = "https://www.asahi.com/international/"
FEED_URL = "https://raw.githubusercontent.com/alcaid77/asahi-international-rss/refs/heads/main/feed.xml"

MAX_ARTICLES = 100

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

def clean(text):
    return re.sub(r"\s+", " ", text or "").strip()

def get_links(html):
    soup = BeautifulSoup(html, "html.parser")
    links = set()

    for a in soup.select("a[href]"):
        href = urljoin(CATEGORY_URL, a.get("href", ""))
        p = urlparse(href)

        if p.netloc not in ("www.asahi.com", "asahi.com"):
            continue

        if not re.search(r"/articles/[^/?]+", p.path):
            continue

        if a.get_text(" ", strip=True):
            links.add(href.split("?")[0])

    return links

def get_date(soup):
    selectors = [
        'meta[property="article:published_time"]',
        'meta[name="article:published_time"]',
        'meta[itemprop="datePublished"]',
        'meta[name="date"]',
        "time[datetime]"
    ]

    for selector in selectors:
        node = soup.select_one(selector)
        if not node:
            continue

        value = node.get("content") or node.get("datetime")

        if value:
            try:
                dt = date_parser.parse(value)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc)
            except Exception:
                pass

    return datetime.now(timezone.utc)

def get_article(page, url):
    try:
        response = page.goto(
            url,
            wait_until="domcontentloaded",
            timeout=35000
        )

        if not response or response.status >= 400:
            logging.warning("文章访问失败：%s", url)
            return None

        page.wait_for_timeout(800)
        soup = BeautifulSoup(page.content(), "html.parser")

        title = ""

        for selector in [
            "h1",
            'meta[property="og:title"]',
            'meta[name="twitter:title"]'
        ]:
            node = soup.select_one(selector)
            if node:
                title = clean(
                    node.get("content") or
                    node.get_text(" ", strip=True)
                )
                if title:
                    break

        if not title:
            logging.warning("未找到标题：%s", url)
            return None

        # 第一优先级：网页原生摘要
        summary = ""

        for selector in [
            'meta[property="og:description"]',
            'meta[name="description"]',
            'meta[name="twitter:description"]'
        ]:
            node = soup.select_one(selector)
            if node:
                value = clean(node.get("content", ""))
                if value and value != title:
                    summary = value
                    break

        # 提取正文段落
        paragraphs = []

        body_selectors = [
            "#MainInner",
            "#main",
            ".ArticleText",
            ".articleText",
            ".ArticleBody",
            ".article-body",
            "article"
        ]

        for selector in body_selectors:
            node = soup.select_one(selector)

            if not node:
                continue

            found = []

            for p in node.select("p"):
                text = clean(p.get_text(" ", strip=True))

                if len(text) < 25:
                    continue

                if any(x in text for x in [
                    "ログイン",
                    "会員登録",
                    "関連記事",
                    "この記事をシェア",
                    "広告"
                ]):
                    continue

                found.append(text)

            if len(found) >= 2:
                paragraphs = found
                break

        # 第二优先级：概括新闻正文
        if not summary and paragraphs:
            if len(paragraphs) <= 3:
                selected = paragraphs
            else:
                selected = [
                    paragraphs[0],
                    paragraphs[len(paragraphs) // 2],
                    paragraphs[-1]
                ]

            summary = " ".join(selected)

        if not summary:
            summary = title

        summary = summary[:1500]

        item = {
            "title": title,
            "link": url,
            "summary": summary,
            "published": get_date(soup)
        }

        logging.info("成功提取：%s", title)
        return item

    except Exception as e:
        logging.warning("文章抓取失败：%s %s", url, e)
        return None

def main():
    links = set()
    results = []

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--no-sandbox"]
        )

        context = browser.new_context(
            locale="ja-JP",
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) "
                "AppleWebKit/537.36 Chrome/131.0.0.0 "
                "Safari/537.36"
            )
        )

        page = context.new_page()

        logging.info("开始抓取朝日新闻国际栏目")

        try:
            page.goto(
                CATEGORY_URL,
                wait_until="domcontentloaded",
                timeout=45000
            )
            page.wait_for_timeout(2000)

            # 滚动页面，加载更多文章
            for i in range(8):
                page.evaluate(
                    "window.scrollTo(0, document.body.scrollHeight)"
                )
                page.wait_for_timeout(1000)

                found = get_links(page.content())
                links.update(found)

                logging.info(
                    "第 %s 次加载，累计发现 %s 篇文章",
                    i + 1, len(links)
                )

        except Exception as e:
            logging.warning("栏目读取异常：%s", e)

        logging.info("栏目共发现 %s 个文章链接", len(links))

        for index, url in enumerate(
            list(links)[:MAX_ARTICLES], 1
        ):
            logging.info(
                "正在处理 %s/%s：%s",
                index, min(len(links), MAX_ARTICLES), url
            )

            item = get_article(page, url)

            if item:
                results.append(item)

            time.sleep(0.4)

        browser.close()

    # 按发布时间排序
    results.sort(
        key=lambda x: x["published"],
        reverse=True
    )

    fg = FeedGenerator()
    fg.title("朝日新闻国际新闻")
    fg.link(href=CATEGORY_URL, rel="alternate")
    fg.link(href=FEED_URL, rel="self")
    fg.description("朝日新闻数字版国际新闻栏目")
    fg.language("ja")
    fg.id(CATEGORY_URL)

    for item in results:
        entry = fg.add_entry()
        entry.id(item["link"])
        entry.title(item["title"])
        entry.link(href=item["link"])
        entry.description(item["summary"])
        entry.pubDate(item["published"])

    fg.rss_file(
        "feed.xml",
        pretty=True,
        encoding="UTF-8"
    )

    logging.info(
        "RSS生成完成，共收录 %s 篇新闻",
        len(results)
    )

if __name__ == "__main__":
    main()
