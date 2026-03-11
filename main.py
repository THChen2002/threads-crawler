# -*- coding: utf-8 -*-
"""
Threads 搜尋頁爬蟲
直接在搜尋結果頁上邊滾邊擷取每則貼文（發文人、時間、內容、連結），不逐篇點入。
並篩選出中文且為知識型問答的文章。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import tempfile
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlparse, parse_qs

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

try:
    import google.genai as genai
    from google.genai.types import GenerateContentConfig
    from google.api_core.exceptions import ResourceExhausted
except ImportError:
    genai = None
    GenerateContentConfig = None
    class ResourceExhausted(Exception): pass

import functions_framework
try:
    from linebot.v3.messaging import Configuration, ApiClient, MessagingApi, PushMessageRequest
    from linebot.v3.messaging.models import TextMessage
except ImportError:
    Configuration = None

from playwright.async_api import async_playwright

VIEWPORT = {"width": 1920, "height": 1080}
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
WAIT_AFTER_LOAD = 3
FILTER_HOURS = 3

LOGIN_PAGE_MARKER = "Log in or sign up for Threads"

# 設定 API Key
API_KEY = os.getenv("GEMINI_API_KEY")

MODEL_NAME = "gemini-2.5-flash"


def init_client() -> "genai.Client | None":
    """建立 google.genai Client，失敗時回傳 None。"""
    if genai is None:
        return None
    if not API_KEY:
        print("❌ 錯誤: 未設定 GEMINI_API_KEY 環境變數。")
        print("請執行: export GEMINI_API_KEY='你的_API_KEY'")
        return None
    return genai.Client(api_key=API_KEY)

def is_chinese(text: str) -> bool:
    """判斷文字是否包含中文字元（Unicode 範圍，無需 API）"""
    for char in text:
        if '\u4e00' <= char <= '\u9fff':
            return True
    return False

def is_chinese_llm(client: "genai.Client", text: str) -> bool:
    """用 LLM 判斷貼文是否主要為中文，是則 True，否則 False。"""
    if not client or len(text.strip()) < 3:
        return is_chinese(text)
    prompt = (
        "以下貼文內容是否「主要為中文」？"
        "（若以中文為主或全中文則為 true，否則 false）\n\n"
        f"貼文：\n---\n{text[:2000]}\n---"
    )
    try:
        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=prompt,
            config=GenerateContentConfig(
                response_mime_type="application/json",
                response_schema={"type": "OBJECT", "properties": {
                    "is_chinese": {"type": "BOOLEAN"},
                }},
            ),
        )
        return json.loads(response.text).get("is_chinese", False)
    except Exception as e:
        print(f"  LLM 中文判斷錯誤: {e}")
        return is_chinese(text)

def is_knowledge_question(client: "genai.Client", text: str) -> bool:
    """用 LLM 判斷貼文是否在問問題，是則 True，否則 False。"""
    if not client or not is_chinese(text):
        return False
    result = analyze_post(client, text)
    return result.get("is_knowledge_question", False)

def analyze_post(client: "genai.Client", post_content: str) -> dict:
    """
    判斷貼文是否為「可回答的知識點問題」。
    先檢查是否包含中文，若無則直接跳過。
    """
    if not is_chinese(post_content):
        return {"is_knowledge_question": False, "reason": "非中文內容"}

    prompt = (
        "判斷以下貼文是否在「詢問」可回答的知識或技術問題"
        "（例如程式語法、工具使用、概念解釋），"
        "且非抱怨、心情、職涯焦慮或純資源分享。\n\n"
        f"貼文內容：\n---\n{post_content}\n---"
    )

    try:
        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=prompt,
            config=GenerateContentConfig(
                response_mime_type="application/json",
                response_schema={"type": "OBJECT", "properties": {
                    "is_knowledge_question": {"type": "BOOLEAN"},
                }},
            ),
        )
        return json.loads(response.text)
    except Exception as e:
        print(f"  LLM 分析錯誤: {e}")
        return {"is_knowledge_question": False}


# 在瀏覽器端執行的 JS：從目前 DOM 中所有可見貼文擷取結構化資料
EXTRACT_POSTS_JS = """
() => {
    const postLinks = Array.from(document.querySelectorAll('a[href*="/post/"]'));
    const seen = new Set();
    const posts = [];

    for (const a of postLinks) {
        let href = (a.getAttribute('href') || '').split('?')[0];
        href = href.replace(/\\/(media|liked_by|reposts)\\/?$/, '');
        if (!href || seen.has(href)) continue;
        seen.add(href);

        const url = href.startsWith('http') ? href : 'https://www.threads.net' + href;

        // 從連結取得作者
        const authorMatch = href.match(/^\\/@([^/]+)/);
        const author = authorMatch ? authorMatch[1] : '';

        // 往上找貼文容器（找到包含夠多文字的祖先）
        let container = a;
        for (let i = 0; i < 12 && container; i++) {
            container = container.parentElement;
            if (!container) break;
            const t = (container.innerText || '').trim();
            if (t.length > 30 && t.includes(author)) break;
        }
        if (!container) continue;

        // 從容器內找 <time>
        const timeEl = container.querySelector('time');
        const postTime = timeEl
            ? (timeEl.getAttribute('datetime') || timeEl.innerText || '')
            : '';

        // 擷取容器內文字，過濾雜訊
        const noise = new Set([
            '熱門', '查看動態', '回覆', '分享', '讚', '更多', '追蹤', '追蹤中', '已驗證',
            'Top', 'View activity', 'Reply', 'Share', 'Like', 'More', 'Translate',
            'Follow', 'Following', 'Verified', 'Pinned', 'Author', '作者', '釘選',
            '翻譯', 'Learn more', '瞭解詳情',
        ]);
        const timeText = timeEl ? timeEl.innerText.trim() : '';
        const raw = (container.innerText || '').split('\\n');
        const cleaned = [];
        let skippedAuthor = false;
        let skippedTime = false;

        for (const line of raw) {
            const t = line.trim();
            if (!t) continue;
            if (noise.has(t)) continue;
            if (/^\\d+$/.test(t) || /^\\d[,.]\\d+$/.test(t)) continue;
            if (/^\\//.test(t)) continue;
            if (!skippedAuthor && t === author) { skippedAuthor = true; continue; }
            if (!skippedTime && t === timeText) { skippedTime = true; continue; }
            cleaned.push(t);
        }
        while (cleaned.length && /^[\\d,.]+$/.test(cleaned[cleaned.length - 1])) {
            cleaned.pop();
        }

        const content = cleaned.join('\\n');
        if (content.length > 5) {
            posts.push({ url, author, post_time: postTime, content });
        }
    }
    return posts;
}
"""

def normalize_url(url: str) -> str:
    url = url.strip()
    if not url or url.startswith("#"):
        return ""
    if not url.startswith("http"):
        url = "https://" + url.lstrip("/")
    url = url.replace("\\?", "?").replace("\\&", "&").replace("\\=", "=")
    return url


def get_dir_name_from_url(url: str, index: int) -> str:
    """從搜尋 URL 的 q= 參數提取關鍵字作為目錄名。若無則用 URL hash。"""
    parsed = urlparse(url)
    q_values = parse_qs(parsed.query).get("q", [])
    if q_values and q_values[0].strip():
        name = q_values[0].strip()
        # 移除檔案系統不允許的字元
        name = re.sub(r'[\\/:*?"<>|]', '_', name)
        return name
    # fallback: 用 URL hash 的前 8 碼
    return hashlib.md5(url.encode()).hexdigest()[:8]


def _get_storage_state_path() -> str:
    """從環境變數 THREADS_LOGIN_STATE 讀取 base64 編碼的 Playwright storage state，
    寫入臨時檔並回傳路徑。"""
    state_b64 = os.getenv("THREADS_LOGIN_STATE", "").strip()
    if not state_b64:
        raise RuntimeError(
            "未設定 THREADS_LOGIN_STATE 環境變數。\n"
            "請先用 Playwright 登入取得 storage state JSON，再以 base64 編碼後填入 .env：\n"
            "  cat threads_login_state.json | base64 | tr -d '\\n'"
        )
    state_json = base64.b64decode(state_b64).decode("utf-8")
    tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False)
    tmp.write(state_json)
    tmp.close()
    return tmp.name


async def scrape_search_page(page, max_scrolls: int = 100) -> list[dict]:
    """
    在搜尋結果頁上邊滾邊擷取貼文。
    因為 Threads 用虛擬捲動（舊貼文會被移出 DOM），
    所以每次滾動後都擷取當前可見的貼文並累積，用 URL 去重。
    """
    all_posts: dict[str, dict] = {}
    no_new = 0

    for i in range(max_scrolls):
        batch = await page.evaluate(EXTRACT_POSTS_JS)
        prev_size = len(all_posts)

        for post in (batch or []):
            url = post.get("url", "")
            if url and url not in all_posts:
                all_posts[url] = post

        if len(all_posts) > prev_size:
            no_new = 0
            print(f"  滾動 {i+1}，累計 {len(all_posts)} 篇貼文")
        else:
            no_new += 1

        if no_new >= 5:
            break

        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await asyncio.sleep(2)
    return list(all_posts.values())


def _filter_by_time(posts: list[dict]) -> list[dict]:
    """去重並篩選 FILTER_HOURS 小時內的貼文。"""
    seen = set()
    unique = []
    for r in posts:
        if r["url"] not in seen:
            seen.add(r["url"])
            unique.append({
                "url": r["url"],
                "author": r.get("author", ""),
                "post_time": r.get("post_time", ""),
                "content": r.get("content", ""),
            })

    filtered = []
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=FILTER_HOURS)

    for post in unique:
        t_str = post.get("post_time", "")
        if not t_str:
            continue
        try:
            if t_str.endswith('Z'):
                t_str = t_str[:-1] + '+00:00'
            dt = datetime.fromisoformat(t_str)
            if dt >= cutoff:
                filtered.append(post)
        except ValueError:
            pass

    return unique, filtered


async def scrape(
    links: list[str],
    *,
    max_scrolls: int = 100,
) -> list[tuple[str, list[dict]]]:
    """爬取每個連結，回傳 list of (keyword, filtered_posts)。"""
    links = [normalize_url(u) for u in links if normalize_url(u)]
    if not links:
        print("沒有有效的連結可爬取。")
        return []

    state_path = _get_storage_state_path()
    results: list[tuple[str, list[dict]]] = []

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(
                viewport=VIEWPORT,
                user_agent=USER_AGENT,
                storage_state=state_path,
            )

            for idx, url in enumerate(links):
                keyword = get_dir_name_from_url(url, idx)
                page = await context.new_page()
                try:
                    print(f"\n載入: {url}")
                    await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    await asyncio.sleep(WAIT_AFTER_LOAD)

                    body = await page.evaluate("() => document.body.innerText")
                    if LOGIN_PAGE_MARKER in (body or ""):
                        print("⚠ 登入狀態已過期，請更新 THREADS_LOGIN_STATE 環境變數。")
                        break

                    posts = await scrape_search_page(page, max_scrolls=max_scrolls)

                    unique, filtered = _filter_by_time(posts)
                    print(f"  全部貼文: {len(unique)} 篇，{FILTER_HOURS} 小時內: {len(filtered)} 篇")

                    results.append((keyword, filtered))
                except Exception as e:
                    print(f"  錯誤: {e}")
                finally:
                    await page.close()

            await browser.close()
    finally:
        os.unlink(state_path)

    return results

def filter_chinese(posts: list[dict]) -> list[dict]:
    """篩選中文貼文，有 Gemini API 時用 LLM 判斷，否則用 Unicode 判斷。"""
    if not posts:
        return []

    client = init_client()
    chinese_posts = []
    use_llm = client is not None

    for post in posts:
        content = post.get("content", "")
        if len(content) < 5:
            continue
        if use_llm:
            time.sleep(1)
            try:
                is_zh = is_chinese_llm(client, content)
            except ResourceExhausted:
                time.sleep(10)
                is_zh = is_chinese_llm(client, content)
        else:
            is_zh = is_chinese(content)
        if is_zh:
            chinese_posts.append(post)

    return chinese_posts


def send_line_push_message(keyword_posts: list[tuple[str, list[dict]]]):
    """將各關鍵字的中文貼文 URL 透過 LINE Push Message 發送，按關鍵字分組。"""
    token = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
    user_id = os.getenv("LINE_USER_ID", "").strip()

    if not token or not user_id:
        print("\n未設定 LINE_CHANNEL_ACCESS_TOKEN 或 LINE_USER_ID，跳過 LINE 推播。")
        return

    if Configuration is None:
        print("\n未安裝 line-bot-sdk，跳過 LINE 推播。")
        return

    # 組成訊息，按關鍵字分組
    sections = []
    total = 0
    for keyword, posts in keyword_posts:
        urls = [p.get("url", "") for p in posts if p.get("url", "").strip()]
        if not urls:
            continue
        total += len(urls)
        section = f"【{keyword}】{len(urls)} 篇\n" + "\n".join(urls)
        sections.append(section)

    if not sections:
        print("\n無符合條件的貼文，跳過 LINE 推播。")
        return

    message_text = f"找到 {total} 篇中文貼文：\n\n" + "\n\n".join(sections)

    try:
        configuration = Configuration(access_token=token)
        with ApiClient(configuration) as api_client:
            api = MessagingApi(api_client)
            api.push_message(PushMessageRequest(
                to=user_id,
                messages=[TextMessage(text=message_text)],
            ))
        print(f"\n已透過 LINE 推播 {total} 篇貼文連結。")
    except Exception as e:
        print(f"\nLINE 推播失敗: {e}")


KEYWORDS = [
    "python",
    "程式設計",
    "claude code",
    "line bot",
    "n8n",
    "AI應用規劃師",
]


def main():
    links = [f"https://www.threads.net/search/?q={keyword}&serp_type=default" for keyword in KEYWORDS]

    # 1. 爬蟲 + 時間篩選
    results = asyncio.run(scrape(links))

    # 2. 對每個關鍵字做中文篩選
    keyword_posts = []
    for keyword, posts in results:
        chinese = filter_chinese(posts)
        print(f"\n【{keyword}】{FILTER_HOURS} 小時內: {len(posts)} 篇，中文: {len(chinese)} 篇")
        keyword_posts.append((keyword, chinese))

    # 3. 發送 LINE 推播
    send_line_push_message(keyword_posts)


@functions_framework.http
def entry_point(request):
    """Cloud Function HTTP 進入點，供 functions-framework 使用。"""
    try:
        main()
        return (json.dumps({"success": True, "message": "Pipeline 執行完成"}, ensure_ascii=False), 200,
                {"Content-Type": "application/json; charset=utf-8"})
    except Exception as e:
        return (json.dumps({"success": False, "message": str(e)}, ensure_ascii=False), 500,
                {"Content-Type": "application/json; charset=utf-8"})


if __name__ == "__main__":
    main()
