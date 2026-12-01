# -*- coding: utf-8 -*-
"""毎朝のリサーチ結果から「仕入れ候補」タブに書く商品を選び、並べる（毎朝の定期作業用）。

使い方（リポジトリの一番上で）:
    python3 sedori/tools/pick_candidates.py <research.js の結果JSON> <keepa_fetch.py のCSV> [--skip <JSON>] [--max 15]
--skip の JSON は {"asins": [...], "brands": [...]}（【見送り】【保留】の商品・ブランドなど、出さないもの）。
結果を JSON で出す（並べた順。各商品に Yahoo! の照合結果 yahoo を付ける）。

決まり（利用者の決定 2026-12-02「リピート商品でなくてもいい。とりあえず今は販売の実績を作りたい」）:
- 手法ごとの優先（リピート向きを先に）はやめ、刈り取り以外の全手法の候補を同じ土俵で並べる。
- 今の出品者が1人の商品は外す（リベ大ノウハウ図書館「Amazon売上ランキングを活用しよう❷」:
  1社しか出品していないものは削除する。Amazon本体・メーカーのみが販売しているものは難しい）。
- 候補の全部を Yahoo! で照合し（JAN が一致する新品だけ。yahoo_check.py と同じ決まり）、並べる順は:
  1. 仕入れ上限より安く買える（送料無料）商品
  2. 送料を確かめれば買えるかもしれない商品
  3. 「食品・飲料」のカテゴリー（利用者は「食品＆飲料」の出品許可あり。ロードマップ 2026-11）
  4. 出品規制がかかりやすいメーカーでない商品
  5. 月の販売数が多い順
- 利益の基準（仕入れ上限）は変えない。ポイントは利益に数えない。
"""
import csv
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from yahoo_check import check  # noqa: E402

ORDER = ['通常', '値上がり', 'リピート向き', 'セラー', 'クーポン', 'トレンド', '即刈り']
RESTRICTED = '出品規制がかかりやすいメーカー'


def main():
    args = sys.argv[1:]
    if len(args) < 2:
        sys.exit('research.js の結果JSON と CSV を指定してください')
    res = json.load(open(args[0], encoding='utf-8'))
    jan = {r.get('ASIN'): (r.get('Product Codes: EAN') or '').split(',')[0].strip()
           for r in csv.DictReader(open(args[1], encoding='utf-8'))}
    skip = {'asins': [], 'brands': []}
    if '--skip' in args:
        skip.update(json.load(open(args[args.index('--skip') + 1], encoding='utf-8')))
    max_n = int(args[args.index('--max') + 1]) if '--max' in args else 15

    items, seen = [], set()
    for mode in ORDER:
        for it in (res.get('modes', {}).get(mode) or {}).get('items') or []:
            a = it.get('asin')
            if not a or a in seen:
                continue
            seen.add(a)
            if a in skip['asins'] or (it.get('brand') or '') in skip['brands']:
                continue
            if it.get('sellers') is not None and it['sellers'] <= 1:
                continue
            items.append(dict(it, mode=mode, jan=jan.get(a, '')))

    for i, it in enumerate(items):
        it['yahoo'] = check({'asin': it['asin'], 'jan': it['jan'], 'limit': it.get('limit')})
        if it['jan'] and i < len(items) - 1:
            time.sleep(1.1)  # Yahoo! の決まり: 1秒に1回まで

    def key(it):
        r = it['yahoo'].get('result')
        food = '食品' in (it.get('category') or '')
        restricted = any(RESTRICTED in n for n in it.get('notes') or [])
        return (0 if r == '仕入れ上限より安い' else 1 if r == '送料を確かめる' else 2,
                0 if food else 1, 1 if restricted else 0, -(it.get('sold') or 0))

    items.sort(key=key)
    print(json.dumps(items[:max_n], ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
