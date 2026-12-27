# -*- coding: utf-8 -*-
"""値上がり商品の、色違い・サイズ違いの Amazon の値段を調べる（「値上がり商品の仕入れ先探し」用）。

使い方（リポジトリの一番上で）:
    python3 -u sedori/tools/variation_check.py <ASINをカンマでつなぐ> [--max 10] [--wait 30]

- 2026-12-27 利用者の依頼「色違いの値段の確認も加えてください」。きっかけ: 象印の電気ケトルの黒が ¥10,250 に値上がり
  していたが、同じ大きさの白は ¥6,400 で、黒が高く売れる見込みが低かった。
- 色だけが違う商品（大きさや型が同じ）が1つでも安ければ「注意」とし、その値段で売ったときの仕入れ上限を出す。
  大きさや型が違う商品は値段が違って当たり前なので、参考として並べるだけにする。
- 仕入れ上限の計算は app.js の初期値と同じ（販売手数料・FBA手数料・その他の経費50円・欲しい利益は販売価格の10%）。
- 値段は Keepa の新品の最安値（New）。トークンは調べる商品1件と、違う色・サイズ1件ごとに1。--max は1商品で調べる
  違う色・サイズの数の上限（トークンを使い切らないための目安）で、色だけが違うものを先に調べる。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from keepa_fetch import call, DOMAIN_JP, NEW  # noqa: E402
from offer_check import wait_tokens  # noqa: E402

COLOR = ('color', 'colorname')
OTHER_COST = 50
PROFIT = 0.10


def arg(args, name, default):
    return int(args[args.index(name) + 1]) if name in args else default


def products(asins, wait_min):
    if not asins:
        return []
    if not wait_tokens(len(asins), wait_min):
        sys.exit('トークンが足りず、色違いの値段を確かめられませんでした')
    return call('product', {'domain': DOMAIN_JP, 'asin': ','.join(asins), 'stats': 1, 'history': 0}).get('products') or []


def new_price(p):
    cur = (p.get('stats') or {}).get('current') or []
    return cur[NEW] if len(cur) > NEW and cur[NEW] is not None and cur[NEW] > 0 else None


def split(attrs):
    """(色, 色以外の属性) に分ける。"""
    color = next((a['value'] for a in attrs if a['dimension'].lower() in COLOR), None)
    rest = sorted((a['dimension'], a['value']) for a in attrs if a['dimension'].lower() not in COLOR)
    return color, rest


def limit_at(price, p):
    pct = (p.get('referralFeePercentage') or p.get('referralFeePercent') or 10) / 100.0
    fba = (p.get('fbaFees') or {}).get('pickAndPackFee')
    return int(price * (1 - pct - PROFIT) - fba - OTHER_COST) if fba else None


def check(p, max_n, wait_min):
    price = new_price(p)
    out = {'asin': p['asin'], 'title': p.get('title'), 'price': price}
    vs = {v['asin']: split(v.get('attributes') or []) for v in p.get('variations') or []}
    color, rest = vs.pop(p['asin'], (None, None))
    if not vs:
        return dict(out, result='色違い・サイズ違いなし')
    same = [a for a, (c, r) in vs.items() if color and c and r == rest]
    order = same + [a for a in vs if a not in same]
    rows = []
    for q in products(order[:max_n], wait_min):
        c, r = vs[q['asin']]
        rows.append({'asin': q['asin'], 'sameExceptColor': q['asin'] in same, 'price': new_price(q),
                     'label': '／'.join([c or ''] + [v for _, v in r]).strip('／')})
    rows.sort(key=lambda x: (not x['sameExceptColor'], x['price'] or 10 ** 9))
    out.update(color=color, others=rows, notChecked=max(0, len(order) - max_n))
    colors = [x for x in rows if x['sameExceptColor'] and x['price']]
    if not colors:
        result = '比べられる色違いなし（値段が分からない、または大きさや型も違う）'
    elif price and colors[0]['price'] < price:
        low = colors[0]
        out['limitAtLowest'] = limit_at(low['price'], p)
        result = '注意: 色違い（%s）が ¥%s で安い' % (low['label'], format(low['price'], ','))
        if out['limitAtLowest'] is not None:
            result += '。その値段で売るなら仕入れ上限は約 ¥%s' % format(out['limitAtLowest'], ',')
    else:
        result = '色違いも同じか高い（最安 ¥%s）' % format(colors[0]['price'], ',')
    return dict(out, result=result)


def main():
    args = sys.argv[1:]
    if not args:
        sys.exit('ASIN を指定してください')
    max_n, wait_min = arg(args, '--max', 10), arg(args, '--wait', 30)
    out = [check(p, max_n, wait_min) for p in products(args[0].split(','), wait_min)]
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
