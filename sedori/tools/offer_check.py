# -*- coding: utf-8 -*-
"""仕入れ候補の出品者（オファー）の名前を Keepa で確かめ、「公式・正規品だけ」の商品に印を付ける（毎朝の定期作業用）。

使い方（リポジトリの一番上で）:
    python3 sedori/tools/offer_check.py <候補のJSON> [--wait 分]
候補のJSON は [{"asin":..., "brand": ブランド名（分かれば）}, ...]。結果を JSON で出す。

決まり（利用者と決めたこと 2026-11-29、案1）:
- 利用者の見分け方「オファー（出品者）の名前が『公式』『正規品』やメーカー名そのものしかない商品は注意
  （知的財産権のおそれ）」を自動で確かめる。仕入れるかどうかは利用者が決める。
- 新品の出品者だけを見る。Amazon 本体は「公式」に数えない（Amazon 本体がいれば「公式だけ」ではない）。
- トークン: 商品1件で約5（offers=20、出品中だけ）、出品者の名前1人で1。上位の候補だけ調べる。
  足りないときは1分に1の回復を --wait 分まで待ち、それでも足りなければ「トークン不足で未確認」とする。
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
    return dict(item, result=verdict, amazon=amazon, sellers=sellers)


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
