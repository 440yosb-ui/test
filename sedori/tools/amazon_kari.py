# -*- coding: utf-8 -*-
"""Amazon から仕入れる（Amazon 刈り取り）ためのトラッキング候補を Keepa で探し、ブランドごとに数える。

使い方（リポジトリの一番上で）:
    python3 sedori/tools/amazon_kari.py <書き出すJSON> [--page N] [--max N] [--wait 分]

利用者の依頼（2026-12-02）: 「Amazon で仕入れる場合のトラッキング候補を Keepa で調べ、ブランドごとに数える表を作る。
出品規制を解除するブランド選びに使う」。考え方: トラッキングをかける時点で、いくらで買えれば利益が出るか
（目標価格）が分かるので、よく候補に出るブランドを先に解除しておけば、Amazon の安売りの通知が来たときに
すぐ仕入れられる。

- 探す条件: Amazon 本体が売っている（Amazon の90日平均の価格が3,000円以上）・先月の購入50以上
  （週1回の書き出しと同じ条件）。販売数の多い順。
- 売値は新品の90日平均（ふだん売れている相場。リベ大 合宿2コマ目「今の値段でなく売れている相場で見る」）。
- 仕入れ上限＝売値−手数料（販売手数料・FBA。2026-12-02 に大口出品へ切り替えたので基本成約料100円は無し）−その他経費50円−欲しい利益200円
  （リサーチツールの初期値と同じ計算。sedori/app.js の setSell）。これを Keepa の目標価格にする。
- 候補にするのは、Amazon がこの90日のうちに仕入れ上限以下まで値下がりしたことがある商品
  （実際に安売りされて、刈り取りできる場面があった商品）。
- 外すもの: 今の出品者が1人（Amazon 本体だけ。リベ大「Amazon売上ランキングを活用しよう❷」の
  「1社しか出品していないものは削除」と、せどり相談室の「Amazon本体出品は相手にしない」）、
  売るのに許可・免許が要る商品（医薬品・お酒など。利用者の決定 2026-11-29。医薬部外品は外さない）。
- メーカー（manufacturer）でも数える。ブランド名は Keepa の表記がばらばらなことがあるため
  （例: 「ザバス」と「SAVAS(ザバス) MILK PROTEIN」）。
- トークン: 検索1回で約11、商品1件で1。足りないときは1分に1の回復を --wait 分まで待つ。
"""
import re
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from keepa_fetch import call, DOMAIN_JP, AMAZON, NEW, COUNT_NEW  # noqa: E402

SMALL_FEE, OTHER, PROFIT_PCT, MIN_PROFIT = 0, 50, 10, 0  # app.js の初期値（smallFee・otherCost・profitPct・minProfit。2026-12-13 に欲しい利益を販売価格の10%に変えた）
DEF_PCT, DEF_FBA = 10, 500  # 手数料が分からないときの初期値（app.js の defPct・defFba）
# 売るのに許可・免許が要る商品（app.js の LICENSE_WORDS の主なもの）。医薬部外品は外さない
LICENSE = re.compile(r'第[123１２３一二三]類医薬品|指定第2類医薬品|要指導医薬品|動物用医薬品|管理医療機器|コンタクトレンズ|'
                     r'ビール|発泡酒|ワイン|日本酒|焼酎|ウイスキー|ウィスキー|リキュール|チューハイ|たばこ')


def v(arr, i):
    if not arr or i >= len(arr) or arr[i] is None or arr[i] < 0:
        return None
    return arr[i]


def wait_tokens(need, deadline):
    while True:
        left = call('token', {}).get('tokensLeft', 0)
        if left >= need:
            return left
        if time.time() + 60 > deadline:
            return left
        time.sleep(60)


def main():
    args = sys.argv[1:]
    if not args:
        sys.exit('書き出す JSON のパスを指定してください')
    page = int(args[args.index('--page') + 1]) if '--page' in args else 0
    max_n = int(args[args.index('--max') + 1]) if '--max' in args else 50
    deadline = time.time() + 60 * (int(args[args.index('--wait') + 1]) if '--wait' in args else 60)

    wait_tokens(12, deadline)
    sel = {'avg90_AMAZON_gte': 3000, 'monthlySold_gte': 50, 'sort': [['monthlySold', 'desc']],
           'perPage': 50, 'page': page}
    asins = (call('query', {'domain': DOMAIN_JP, 'selection': json.dumps(sel)}).get('asinList') or [])[:max_n]

    products = []
    for i in range(0, len(asins), 10):
        chunk = asins[i:i + 10]
        left = wait_tokens(len(chunk), deadline)
        if left < len(chunk):
            break
        d = call('product', {'domain': DOMAIN_JP, 'asin': ','.join(chunk), 'stats': 90, 'history': 0})
        products.extend(d.get('products') or [])

    rows = []
    for p in products:
        s = p.get('stats') or {}
        cur, avg90, mins = s.get('current'), s.get('avg90'), s.get('min') or []
        sell = v(avg90, NEW)
        amz_now, amz_avg = v(cur, AMAZON), v(avg90, AMAZON)
        amz_min = mins[AMAZON][1] if len(mins) > AMAZON and mins[AMAZON] and mins[AMAZON][1] >= 0 else None
        if sell is None or amz_avg is None:
            continue
        title = p.get('title') or ''
        if LICENSE.search(title) and '医薬部外品' not in title:
            continue
        sellers = v(cur, COUNT_NEW)
        if sellers is not None and sellers <= 1:
            continue
        fees = p.get('fbaFees') or {}
        pct = p.get('referralFeePercentage') or p.get('referralFeePercent') or DEF_PCT
        fba = fees.get('pickAndPackFee') or DEF_FBA
        limit = round(sell - (sell * pct / 100 + fba + SMALL_FEE) - OTHER - max(MIN_PROFIT, round(sell * PROFIT_PCT / 100)))
        oos = s.get('outOfStockPercentage90') or []
        rows.append({
            'asin': p.get('asin'), 'title': title, 'brand': p.get('brand') or p.get('manufacturer') or '',
            'maker': p.get('manufacturer') or p.get('brand') or '',
            'category': ((p.get('categoryTree') or [{}])[0]).get('name', ''),
            'sell': sell, 'limit': limit, 'amazonNow': amz_now, 'amazonAvg90': amz_avg, 'amazonMin90': amz_min,
            'amazonOos90': v(oos, AMAZON), 'sold': p.get('monthlySold'), 'sellers': sellers,
            'candidate': amz_min is not None and limit > 0 and amz_min <= limit,
        })
    brands = {}
    for r in rows:
        if r['candidate']:
            b = brands.setdefault(r['maker'], {'maker': r['maker'], 'brands': [], 'count': 0, 'sold': 0, 'asins': []})
            if r['brand'] not in b['brands']:
                b['brands'].append(r['brand'])
            b['count'] += 1
            b['sold'] += r['sold'] or 0
            b['asins'].append(r['asin'])
    out = {'page': page, 'checked': len(rows), 'candidates': [r for r in rows if r['candidate']],
           'brands': sorted(brands.values(), key=lambda b: (-b['count'], -b['sold'])),
           'tokensLeft': call('token', {}).get('tokensLeft')}
    json.dump(out, open(args[0], 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(json.dumps({k: out[k] for k in ('page', 'checked', 'tokensLeft')} | {'candidates': len(out['candidates'])}, ensure_ascii=False))


if __name__ == '__main__':
    main()
