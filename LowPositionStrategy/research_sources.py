"""只读验证公开研究元数据与上游行情实现，结果用于研究笔记。"""
import json
from pathlib import Path
import requests

ROOT = Path(__file__).resolve().parent


def main():
    results = []
    for title in ["Another look at trading costs and short-term reversal profits",
                  "Stock Market Declines and Liquidity",
                  "Simple Technical Trading Rules and the Stochastic Properties of Stock Returns"]:
        r = requests.get("https://api.crossref.org/works", params={"query.title": title, "rows": 1}, timeout=20)
        r.raise_for_status()
        entry = r.json()["message"]["items"][0]
        results.append({k: entry.get(k) for k in ("title", "author", "DOI", "URL", "published", "abstract")})
    url = "https://raw.githubusercontent.com/akfamily/akshare/main/akshare/stock/stock_hist_tx.py"
    path = ROOT / "output" / "research"
    path.mkdir(parents=True, exist_ok=True)
    (path / "papers.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        r = requests.get(url, timeout=10)
        r.raise_for_status()
        source = r.text
    except requests.RequestException:
        import inspect
        import akshare as ak
        source = inspect.getsource(ak.stock_zh_a_hist_tx)
    (path / "stock_hist_tx.py.txt").write_text(source, encoding="utf-8")
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
