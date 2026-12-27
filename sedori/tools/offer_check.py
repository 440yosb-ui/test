# -*- coding: utf-8 -*-
"""仕入れ候補の出品者（オファー）の名前を Keepa で確かめ、「公式・正規品だけ」の商品に印を付ける（毎朝の定期作業用）。

使い方（リポジトリの一番上で）:
    python3 sedori/tools/offer_check.py <候補のJSON> [--wait 分]
候補のJSON は [{"asin":..., "brand": ブランド名（分かれば）, "price": 計算に使った販売価格, "limit": 仕入れ上限,
"yahoo": Yahoo! の最安値（分かれば）}, ...]。price・limit・yahoo は無くてもよい。結果を JSON で出す。

決まり（利用者と決めたこと 2026-11-29、案1）:
- 利用者の見分け方「オファー（出品者）の名前が『公式』『正規品』やメーカー名そのものしかない商品は注意
  （知的財産権のおそれ）」を自動で確かめる。仕入れるかどうかは利用者が決める。
- 新品の出品者だけを見る。Amazon 本体は「公式」に数えない（Amazon 本体がいれば「公式だけ」ではない）。
- トークン: 商品1件で約5（offers=20、出品中だけ）、出品者の名前1人で1。上位の候補だけ調べる。
  足りないときは1分に1の回復を --wait 分まで待ち、それでも足りなければ「トークン不足で未確認」とする。
- いまのカートの値段（2026-12-08 利用者の決定「案A」）: 出品者を確かめるときに取る商品データに、カートの値段が
  もともと入っているので、追加のトークンなしで一緒に確かめる。計算に使った販売価格（price）よりカートが安ければ、
  仕入れ上限をカートの値段で計算し直した目安（limitByCart）を出し、Yahoo! の最安値がそれより高ければ「利益が出ない」とする。
  きっかけ: 2026-12-08 のエレコムのルーター（朝はメーカー直営が在庫切れで ¥17,430、昼には直営が ¥9,980 でカートを取っていた）。
- API キーは環境変数 KEEPA_API_KEY から読む（keepa_fetch.py と同じ）。
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from keepa_fetch import call, DOMAIN_JP  # noqa: E402

# 名前にこれが入っていたら「公式・正規品」の出品者とみなす
OFFICIAL = re.compile(r'公式|正規品|正規代理|正規販売|正規取扱|正規店|直営|直販|オフィシャル|official|メーカー直', re.I)
PRODUCT_COST = 5  # offers=20 で出品中だけのとき（2026-11-29 の試しで5）
NEW = 1  # Keepa の condition: 1 が新品


def norm(s):
    return re.sub(r'[\s　・\-_.,（）()【】\[\]「」]', '', (s or '')).lower()


def is_official(name, business, brand):
    text = (name or '') + ' ' + (business or '')
    if OFFICIAL.search(text):
        return True
    b = norm(brand)
    n = norm(name)
    # ブランド名が短すぎると別のお店に当たるので、3文字以上のときだけ名前との一致を見る
    if len(b) >= 3 and (b in n or b in norm(business)):
        return True
    # お店の名前がブランド名の一部になっている場合（例: ブランド「屋久島ウコンの「安心農園やまの」」とお店「安心農園やまの」。2026-11-30 に見逃した例）
    return len(n) >= 3 and n in b


def wait_tokens(need, wait_min):
    """必要なトークンがたまるまで待つ。待てなければ False。"""
    deadline = time.time() + wait_min * 60
    while True:
        left = call('token', {}).get('tokensLeft', 0)
        if left >= need:
            return True
        if time.time() + 60 > deadline:
            return False
        time.sleep(60)


def check(item, cache, wait_min):
    asin = item.get('asin')
    if not wait_tokens(PRODUCT_COST + 3, wait_min):
        return dict(item, result='トークン不足で未確認')
    d = call('product', {'domain': DOMAIN_JP, 'asin': asin, 'offers': 20, 'only-live-offers': 1, 'stats': 1, 'history': 0})
    p = (d.get('products') or [{}])[0]
    offers = [o for o in (p.get('offers') or []) if o.get('condition') == NEW]
    if not offers:
        return dict(item, result='新品の出品者が見つからず')
    amazon = any(o.get('isAmazon') for o in offers)
    ids = sorted({o['sellerId'] for o in offers if o.get('sellerId') and not o.get('isAmazon')})
    todo = [i for i in ids if i not in cache]
    if todo:
        if not wait_tokens(len(todo), wait_min):
            return dict(item, result='トークン不足で未確認')
        for i in range(0, len(todo), 100):
            s = call('seller', {'domain': DOMAIN_JP, 'seller': ','.join(todo[i:i + 100])}).get('sellers') or {}
            for sid in todo[i:i + 100]:
                info = s.get(sid) or {}
                cache[sid] = (info.get('sellerName') or '', info.get('businessName') or '')
    brand = item.get('brand') or p.get('brand') or p.get('manufacturer') or ''
    sellers = [{'name': cache[i][0], 'official': is_official(cache[i][0], cache[i][1], brand)} for i in ids]
    n_off = sum(1 for s in sellers if s['official'])
    total = len(sellers) + (1 if amazon else 0)
    if sellers and n_off == len(sellers) and not amazon:
        verdict = '出品者が公式・正規品だけ（知的財産権に注意）'
    elif n_off:
        verdict = '公式・正規品以外の出品者もいる（%d人中、公式・正規品%d人）' % (total, n_off)
    else:
        verdict = '公式・正規品の出品者はいない（%d人）' % total
    return dict(item, result=verdict, amazon=amazon, sellers=sellers, cart=cart_check(item, p))


def cart_check(item, p):
    """いまのカートの値段と、計算に使った販売価格を比べる（追加のトークンは使わない）。"""
    s = p.get('stats') or {}
    bb = s.get('buyBoxPrice')
    if bb is None or bb <= 0:
        return {'note': 'いまカートを取っている出品者がいない（カートの値段が分からない）'}
    if s.get('buyBoxIsUsed'):  # 新品だけを見る（2026-12-27 利用者の依頼）
        return {'note': 'いまのカートは中古品（新品のカートの値段が分からない）'}
    out = {'price': bb, 'fba': bool(s.get('buyBoxIsFBA')), 'amazon': bool(s.get('buyBoxIsAmazon'))}
    price, limit, yahoo = item.get('price'), item.get('limit'), item.get('yahoo')
    if price and limit is not None and bb < price:
        pct = (p.get('referralFeePercentage') or p.get('referralFeePercent') or 10) / 100.0
        # 販売価格が下がった分だけ、販売手数料（割合）を除いた額が仕入れ上限から減る（FBA手数料は変わらないとみなす目安）
        out['limitByCart'] = int(round(limit - (price - bb) * (1 - pct)))
        msg = 'いまのカートは ¥{:,}（計算に使った ¥{:,} より安い）。カートの値段なら仕入れ上限は約 ¥{:,}'.format(bb, price, out['limitByCart'])
        if yahoo and yahoo > out['limitByCart']:
            msg += '。Yahoo! の ¥{:,} では利益が出ない'.format(yahoo)
        out['note'] = msg
    else:
        out['note'] = 'いまのカートは ¥{:,}（計算に使った値段と同じか高い）'.format(bb)
    return out


def main():
    args = sys.argv[1:]
    if not args:
        sys.exit('候補の JSON を指定してください')
    wait_min = int(args[args.index('--wait') + 1]) if '--wait' in args else 40
    items = json.load(open(args[0], encoding='utf-8'))
    cache = {}
    out = [check(it, cache, wait_min) for it in items]
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
