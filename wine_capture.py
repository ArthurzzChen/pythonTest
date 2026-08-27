#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
wine_capture.py — 自動翻頁 + 全頁截圖 + 合併成PDF 的小工具

設計給你的 Mac 在本機直接跑（不是雲端），因為要看到真正渲染出來的網頁，
需要你電腦上正常的網路連線（跟登入狀態，如果網站需要登入的話）。

重點：截圖用的是 Playwright 的「整頁截圖」(full_page=True)，它會自己把整個
頁面捲完再無縫拼接成一張完整圖片，不需要你手動去算捲動距離、也不會有接不
起來、重疊或斷行的問題。

流程：
  1. 開一個看得到的 Chrome 視窗（方便你第一次手動登入 / 關閉彈窗）。
  2. 對每一頁：等待清單載入 → 整頁截圖存成 PNG。
  3. 把網址裡的頁碼往後推一頁，重複，直到偵測到「已經沒有新內容」或到達
     你指定的最大頁數為止，自動停止。
  4. 把所有截圖依序合併成一份 PDF。
  5. 如果加 --ocr，會順便用 Tesseract 對每張截圖跑 OCR，把文字也存成一份
     txt，方便你之後直接用文字分析，不用整份 PDF 用眼睛看。

──────────────────────────────
安裝（只需要做一次）：

  python3 -m venv venv
  source venv/bin/activate
  pip3 install playwright pillow
  playwright install chromium

  # 如果要用 --ocr（選用）：
  brew install tesseract tesseract-lang
  pip3 install pytesseract

──────────────────────────────
用法：

  python3 wine_capture.py "你的酒款清單網址" --max-pages 20

  範例（你給的那個網址）：
  python3 wine_capture.py \
    "https://www.icheers.tw/iCheers/Wine/WineList/wine_list/1/40/0/0/RE01/0/1001/2000/CR0001/0/VT2014/VT2016/0/0/1/0/3/0/0/0/0/0/0/0/0/1/0/0%7C0" \
    --max-pages 30 --ocr

  完成後會在 ./wine_capture_out/ 資料夾看到：
    page_01.png, page_02.png, ...   每一頁的整頁截圖
    wine_list.pdf                    全部截圖合併的PDF
    ocr_text.txt                     （加 --ocr 才有）每頁OCR出來的文字

參數：
  url            起始網址，網址裡要能找到 "wine_list" 這個路徑片段，
                 程式會把它後面那一段當成頁碼，自動 +1 往下一頁跑。
                 （這正好符合你給的 icheers.tw 網址格式）
  --out          輸出資料夾，預設 wine_capture_out
  --max-pages    最多抓幾頁，預設 30，避免網站一直重複回傳同樣內容時抓不停
  --wait         每頁載入後多等幾秒再截圖，給 JS 把清單渲染出來，預設 2.5 秒
                 如果你發現截圖截到清單還沒跑出來，可以調大這個數字
  --headless     背景執行、不開視窗（預設是會開視窗，方便你手動登入/關彈窗）
  --ocr          順便對每張截圖做 OCR，輸出文字檔
  --lang         OCR 語言，預設 "chi_tra+eng"（繁中+英文）
"""

import argparse
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


def build_page_url(base_url: str, page_num: int) -> str:
    """把網址裡 'wine_list' 後面那一段換成指定頁碼。"""
    parts = urlsplit(base_url)
    segments = parts.path.split("/")
    try:
        idx = segments.index("wine_list")
    except ValueError:
        raise SystemExit(
            "找不到網址中的 'wine_list' 這個路徑片段。\n"
            "這個工具預設是照你給的 icheers.tw 網址格式（.../wine_list/頁碼/每頁筆數/...）來翻頁的。\n"
            "如果你要用在別的網站，網址結構不同，需要另外調整 build_page_url() 這個函式。"
        )
    page_seg_idx = idx + 1
    if page_seg_idx >= len(segments):
        raise SystemExit("網址格式跟預期不符（wine_list 後面沒有頁碼欄位）。")
    segments[page_seg_idx] = str(page_num)
    new_path = "/".join(segments)
    return urlunsplit((parts.scheme, parts.netloc, new_path, parts.query, parts.fragment))


def main():
    parser = argparse.ArgumentParser(description="自動翻頁截圖 + 合併PDF 工具")
    parser.add_argument("url", help="起始網址（需含 wine_list/頁碼/... 這種格式）")
    parser.add_argument("--out", default="wine_capture_out", help="輸出資料夾名稱")
    parser.add_argument("--max-pages", type=int, default=30, help="最多抓幾頁")
    parser.add_argument("--wait", type=float, default=2.5, help="每頁載入後等待秒數")
    parser.add_argument("--headless", action="store_true", help="背景執行，不開視窗")
    parser.add_argument("--ocr", action="store_true", help="對每張截圖做 OCR，輸出文字檔")
    parser.add_argument("--lang", default="chi_tra+eng", help="OCR 語言")
    args = parser.parse_args()

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.exit(
            "找不到 playwright，請先安裝：\n"
            "  pip3 install playwright\n"
            "  playwright install chromium"
        )
    try:
        from PIL import Image
    except ImportError:
        sys.exit("找不到 Pillow，請先安裝：\n  pip3 install pillow")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    screenshots = []
    prev_text = None

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=args.headless)
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        for i in range(1, args.max_pages + 1):
            url = build_page_url(args.url, i)
            print(f"[第 {i} 頁] 開啟 {url}")
            page.goto(url, wait_until="load", timeout=60000)

            if i == 1 and not args.headless:
                input(
                    "\n若這一頁有出現登入畫面或 cookie/彈窗，請先在瀏覽器視窗裡手動處理，"
                    "\n處理完後回到這裡按 Enter 繼續 ...\n"
                )

            page.wait_for_timeout(int(args.wait * 1000))
            body_text = page.inner_text("body")

            if prev_text is not None and body_text.strip() == prev_text.strip():
                print("這一頁內容跟上一頁完全相同，判斷已經到最後一頁了，停止。")
                break
            if not re.search(r"\$|NT\$|元", body_text):
                print("這一頁沒偵測到價格相關文字，可能已經沒有酒款了，停止。")
                break

            shot_path = out_dir / f"page_{i:02d}.png"
            page.screenshot(path=str(shot_path), full_page=True)
            screenshots.append(shot_path)
            print(f"  已截圖：{shot_path}")

            prev_text = body_text

        browser.close()

    if not screenshots:
        sys.exit("沒有截到任何頁面，請確認網址、登入狀態，或加大 --wait 再試一次。")

    pdf_path = out_dir / "wine_list.pdf"
    imgs = [Image.open(p).convert("RGB") for p in screenshots]
    imgs[0].save(pdf_path, save_all=True, append_images=imgs[1:])
    print(f"\n已合併成 PDF：{pdf_path}（共 {len(screenshots)} 頁）")

    if args.ocr:
        try:
            import pytesseract
        except ImportError:
            print(
                "\n未安裝 pytesseract，跳過 OCR。若要使用，請先安裝：\n"
                "  brew install tesseract tesseract-lang\n"
                "  pip3 install pytesseract"
            )
        else:
            all_text = []
            for shot_path in screenshots:
                txt = pytesseract.image_to_string(Image.open(shot_path), lang=args.lang)
                all_text.append(f"===== {shot_path.name} =====\n{txt}\n")
            ocr_path = out_dir / "ocr_text.txt"
            ocr_path.write_text("\n".join(all_text), encoding="utf-8")
            print(f"已輸出 OCR 文字：{ocr_path}")


if __name__ == "__main__":
    main()
