# -*- coding: utf-8 -*-
"""問屋（スーパーデリバリーなど）で利用者が見つけた商品を、Keepa で判定する（毎朝の定期作業と、会話に JAN を貼られたとき用）。

使い方（リポジトリの一番上で）:
    python3 -u sedori/tools/wholesale_check.py <商品のJSON> [--wait 分] [--unlocked ブランド,ブランド]
商品のJSON は [{"row": シートの行, "jan": ..., "asin": 分かれば, "cost": 卸値（税込・1個）, "ship": 送料の合計（税込）,
"qty": 注文する個数, "packs": Amazonの1個を作るのに要る個数, "amazonOk": "よい|だめ|分からない",
"priceRule": "なし|あり|分からない"}, ...]。結果を JSON で出す。

根拠と決まり:
- 「せどり事業 ロードマップ」4「現状打破の方針」・6「スーパーデリバリーの使い方」・9【新しい依頼 2026-12-20】
  （2026-12-23 利用者の了承）。Claude は問屋のサイトを見ない。利用者が書いた値だけを使う。
- 計算はリサーチツール（app.js の DEFAULTS）と同じ: 仕入れ上限 = 販売価格 − 販売手数料 − FBA手数料 − その他50円 − 販売価格の10%。
  販売価格はいまのカートの値段。カートが無ければ新品の最安値。
- 送料は注文する個数で割って1個分に足す。ポイントは数えない（利用者の決定）。
- 月の販売数50以上・1か月以内に売れる: リベ大 合宿 2025年8月 1コマ目（ロードマップ6の選ぶ基準）。
- Amazon本体がいない、出品者が1人だけ・公式だけの商品は避ける: ロードマップ6の選ぶ基準。
- 出品規制は Keepa では分からない。食品＆飲料は許可済み、ほかは「申請画面で確かめて」とする。
- トークン: JAN の検索で見つかった商品1件につき1、出品者の確認で約5＋出品者1人1。Amazon で売れない商品には使わない。
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from keepa_fetch import call, DOMAIN_JP, FOOD_CATEGORY, NEW, AMAZON, COUNT_NEW  # noqa: E402
from offer_check import check as offer_check, wait_tokens  # noqa: E402

PROFIT_PCT, OTHER_COST, DEF_PCT, DEF_FBA = 10, 50, 10, 500  # app.js の DEFAULTS と同じ
MIN_SOLD = 50
# 売るのに許可・免許が要る商品（利用者の依頼 2026-11-29。詳しい判定は app.js の isLicenseItem）
LICENSE = re.compile(r'> お酒|医薬品|コンタクトレンズ|管理医療機器|たばこ')
# 商品名に出てくる「3個セット」「×24本」など、まとめ売りのしるし
PACK = re.compile(r'(\d+)\s*(?:個|本|袋|箱|枚|缶|パック|セット|点)\s*(?:セット|入|組)|[×xX]\s*(\d+)|(\d+)\s*(?:セット|ケース)')


def num(arr, i):
    return arr[i] if arr and i < len(arr) and arr[i] is not None and arr[i] >= 0 else None


def lookup(item, wait_min):
    """JAN か ASIN で Amazon の商品を探す。同じ JAN に複数あれば、月の販売数が多い順。"""
    if not wait_tokens(5, wait_min):
        return None
    params = {'domain': DOMAIN_JP, 'stats': 90, 'history': 0}
    if item.get('asin'):
        params['asin'] = item['asin']
    else:
        params['code'] = re.sub(r'\D', '', str(item.get('jan') or ''))
    found = [p for p in (call('product', params).get('products') or []) if p.get('title')]
    return sorted(found, key=lambda p: -(p.get('monthlySold') or 0))


def money(price, pct, fba, cost):
    """1個の利益と仕入れ上限。"""
    net = price - price * pct / 100.0 - fba - OTHER_COST
    return int(round(net - cost)), int(round(net - price * PROFIT_PCT / 100.0))


def judge(item, wait_min, unlocked, cache):
    base = {k: item.get(k) for k in ('row', 'jan')}
    if item.get('amazonOk') == 'だめ':
        return dict(base, verdict='見送り', reasons=['出展者が Amazon での販売を禁止している'])
    if not (item.get('jan') or item.get('asin')) or not item.get('cost'):
        return dict(base, verdict='要確認', reasons=['JAN と卸値（税込）を書いてください'])
    found = lookup(item, wait_min)
    if found is None:
        return dict(base, verdict='', reasons=['トークン不足で未確認'])
    if not found:
        return dict(base, verdict='要確認', reasons=['この JAN の商品が Amazon（Keepa）で見つからない'])

    p = found[0]
    s = p.get('stats') or {}
    brand = p.get('brand') or p.get('manufacturer') or ''
    offers = offer_check({'asin': p['asin'], 'brand': brand}, cache, wait_min)
    cart = (offers.get('cart') or {}).get('price')
    price = cart or num(s.get('current'), NEW)
    tree = ' > '.join(c['name'] for c in (p.get('categoryTree') or []))
    out = dict(base, asin=p['asin'], title=p['title'], brand=brand, category=tree,
               others=[{'asin': q['asin'], 'title': q['title'], 'sold': q.get('monthlySold')} for q in found[1:4]],
               offers=offers.get('result'), sellerNames=[x['name'] for x in offers.get('sellers') or []])
    if not price:
        return dict(out, verdict='要確認', reasons=['いま新品の値段が無い（在庫切れ）'])

    packs = item.get('packs') or 1
    qty = item.get('qty') or 1
    unit = int(round((item['cost'] + (item.get('ship') or 0) / float(qty)) * packs))
    ref = p.get('referralFeePercentage') or p.get('referralFeePercent')
    fee = (p.get('fbaFees') or {}).get('pickAndPackFee')
    pct, fba = ref or DEF_PCT, fee or DEF_FBA
    profit, limit = money(price, pct, fba, unit)
    avg90 = num(s.get('avg90'), NEW)
    sold = p.get('monthlySold') if (p.get('monthlySold') or 0) > 0 else None
    sellers = len(offers['sellers']) + (1 if offers.get('amazon') else 0) if 'sellers' in offers else num(s.get('current'), COUNT_NEW)
    amazon = bool(offers.get('amazon')) or num(s.get('current'), AMAZON) is not None
    units = qty / float(packs)
    months = round(units / (sold / float(sellers + 1)), 1) if sold and sellers is not None else None
    out.update(price=price, priceFrom='カート' if cart else '新品の最安値', unitCost=unit, limit=limit, profit=profit,
               rate=round(profit * 100.0 / price, 1), feesEstimated=ref is None or fee is None, avg90=avg90,
               sold=sold, sellers=sellers, amazon=amazon, months=months)

    if p.get('rootCategory') == FOOD_CATEGORY:
        out['restriction'] = '食品＆飲料の許可あり（メーカーごとの規制が残ることがある。申請画面で確かめて）'
    elif any(b and b.lower() in brand.lower() for b in unlocked):
        out['restriction'] = '解除済みのブランド'
    else:
        out['restriction'] = '規制ありの見込み（申請画面で確かめて）'

    if unit > limit:
        why = '赤字になる' if profit < 0 else '利益率が10%に届かない'
        return dict(out, verdict='見送り', reasons=['%s（仕入れ値 ¥%s、仕入れ上限 ¥%s）' % (why, format(unit, ','), format(limit, ','))])

    warn = []
    if LICENSE.search(tree):
        warn.append('売るのに許可・免許が要る商品かもしれない')
    m = PACK.search(p['title'])
    if packs == 1 and (m or (p.get('packageQuantity') or 1) > 1):
        warn.append('Amazon はまとめ売りかもしれない。入り数が同じか確かめて')
    if amazon:
        warn.append('Amazon 本体が売っている')
    if '公式・正規品だけ' in (offers.get('result') or ''):
        warn.append('出品者が公式・正規品だけ（知的財産権に注意）')
    elif sellers == 1:
        warn.append('出品者が1人だけ')
    if 'トークン不足' in (offers.get('result') or ''):
        warn.append('トークン不足で出品者を確かめていない')
    if sold is None:
        warn.append('月の販売数が分からない（Keepa のグラフで確かめて）')
    elif sold < MIN_SOLD:
        warn.append('月の販売数が50個より少ない')
    if months is not None and months > 1:
        warn.append('注文する数を売り切るのに約%sか月かかる見込み（目安は1か月以内）' % months)
    if avg90 and money(avg90, pct, fba, unit)[0] < 0:
        warn.append('90日の平均 ¥%s まで下がると赤字' % format(avg90, ','))
    if item.get('amazonOk') != 'よい':
        warn.append('Amazon で売ってよいかを出展者の取引条件で確かめて')
    if item.get('priceRule') != 'なし':
        warn.append('値段の指定があるかを確かめて' if item.get('priceRule') != 'あり' else '値段の指定あり（守れる値段か確かめて）')
    return dict(out, verdict='要確認' if warn else '試す候補', reasons=warn or ['5〜10個から試す（ロードマップ4）'])


def main():
    args = sys.argv[1:]
    if not args:
        sys.exit('商品の JSON を指定してください')
    wait_min = int(args[args.index('--wait') + 1]) if '--wait' in args else 40
    unlocked = args[args.index('--unlocked') + 1].split(',') if '--unlocked' in args else []
    cache = {}
    items = json.load(open(args[0], encoding='utf-8'))
    print(json.dumps([judge(i, wait_min, unlocked, cache) for i in items], ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
