# -*- coding: utf-8 -*-
"""利益商品の出品者から「せどらー」を見つけ、その人の扱い商品を Keepa で取り出す（セラーリサーチの自動化）。

利用者の依頼（2026-12-08）: 朝のリサーチで利益商品が見つかったら、その商品を扱っている出品者の中から
せどらー（業者・メーカーではない人）を見つけ、その人が扱っている商品からまた利益商品を探す。
手法の根拠はリベ大（リサーチツールの手法「セラー」の説明。じゅんKさんの記事）:
「利益が出た商品を1つ見つけたら、その商品を売っている出品者の商品一覧から、ほかの利益商品を拾う。
出品数が100件前後の、自分より少し上くらいの個人の出品者を選ぶ（数千件の業者は手法が違うので避ける）」。

使い方（リポジトリの一番上で）:
    python3 -u sedori/tools/seller_chain.py <利益商品のJSON> <出力フォルダ> [--max-sellers 3] [--max-asins 150]
        [--skip-sellers ID,ID,...] [--max-minutes 110] [--max-gen 3]
利益商品のJSON は [{"asin":..., "brand": ブランド名（分かれば）, "gen": 世代}, ...]。
gen は連鎖の世代（利用者の依頼 2026-12-10「見つけた利益商品から、また別のせどらーを探して、どんどん連鎖的に」）:
朝のリサーチで見つけた利益商品は 0。gen=g の商品から見つけた出品者は g+1 世代、その出品者の扱い商品から
見つけた利益商品は、その出品者と同じ g+1 を付けて、同じ出力フォルダでもう一度このコマンドに渡す。
gen が --max-gen 以上の商品はそれ以上広げない（際限なく広がってトークンを使い切らないため。3 は実務担当が決めた目安）。
出力フォルダに seller_<出品者ID>.csv（keepa_fetch.py と同じ列。research.js にそのまま通せる）と
chain.json（見つけた出品者と、せどらーかどうかの見立て・理由）を書く。

決まり:
- せどらーの見分け（名前と Keepa の出品者情報だけで判断するので完全ではない）:
  Amazon 本体、名前に「公式」「正規品」「直営」などが入る人、ブランド名が名前に入る人（メーカー）は外す。
  出品数が 1,000 件以上の人は外す（リベ大の「100件前後」と「数千件の業者」の間の区切りとして実務担当が決めた目安。資料の数字ではない）。
  出品数が分からないときは、ブランドごとの商品数の合計で代わりにする。
  残った人を、出品数が 100 件に近い順に並べ、上から --max-sellers 人を調べる。
- トークン: 商品の出品者一覧が 10人ごとに約6、出品者の情報1人で1、扱い商品の一覧が1人約10、商品1件で1。
  1分に1ずつ回復するのを待ちながら進む。日本時間の 3:30 を過ぎたら、毎朝の作業のトークンを残すため止める。
  --max-minutes を過ぎたら止める（続きは同じコマンドをもう一度実行すれば、済んだ出品者を飛ばして続ける）。
- Amazon のページは開かない（Keepa の API だけ）。API キーは環境変数 KEEPA_API_KEY（keepa_fetch.py と同じ）。
"""
import csv
import datetime
import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from keepa_fetch import call, row, HEADERS, DOMAIN_JP  # noqa: E402
from offer_check import is_official  # noqa: E402

MAX_STORE = 1000   # これ以上の出品数は業者とみなす（目安。上の説明を参照）
TARGET_STORE = 100  # リベ大「出品数が100件前後」
JST = datetime.timezone(datetime.timedelta(hours=9))


class Stop(Exception):
    pass


def arg(args, name, default):
    return args[args.index(name) + 1] if name in args else default


def deadline_jst():
    now = datetime.datetime.now(JST)
    d = now.replace(hour=3, minute=30, second=0, microsecond=0)
    return d if d > now else d + datetime.timedelta(days=1)


def make_wait(end_time):
    def wait(need):
        while True:
            if datetime.datetime.now(JST) > end_time:
                raise Stop('時間切れ（毎朝の作業のトークンを残すため／--max-minutes）')
            left = call('token', {}).get('tokensLeft', 0)
            if left >= need:
                return
            time.sleep(60 * min(10, max(1, need - left)))
    return wait


def store_count(s):
    t = s.get('totalStorefrontAsins')
    if isinstance(t, list) and len(t) >= 2 and t[-1] is not None and t[-1] >= 0:
        return t[-1]
    stats = s.get('sellerBrandStatistics') or []
    return sum(b.get('productCount') or 0 for b in stats) or None


def judge(s, brand):
    name, business = s.get('sellerName') or '', s.get('businessName') or ''
    n = store_count(s)
    if is_official(name, business, brand):
        return False, '名前が公式・正規品・メーカー', n
    if n is not None and n >= MAX_STORE:
        return False, '出品数が多い（約%d件。業者とみなす）' % n, n
    brands = [b.get('brand') for b in (s.get('sellerBrandStatistics') or [])[:5]]
    return True, 'せどらーらしい（出品数 約%s件、主なブランド: %s）' % (n if n is not None else '不明', '・'.join(b for b in brands if b)), n


def main():
    args = sys.argv[1:]
    if len(args) < 2:
        sys.exit('利益商品の JSON と出力フォルダを指定してください')
    items = json.load(open(args[0], encoding='utf-8'))
    out_dir = args[1]
    os.makedirs(out_dir, exist_ok=True)
    max_sellers = int(arg(args, '--max-sellers', 3))
    max_asins = int(arg(args, '--max-asins', 150))
    max_gen = int(arg(args, '--max-gen', 3))
    skip = set(filter(None, arg(args, '--skip-sellers', '').split(',')))
    end = min(deadline_jst(), datetime.datetime.now(JST) + datetime.timedelta(minutes=int(arg(args, '--max-minutes', 110))))
    wait = make_wait(end)

    state_path = os.path.join(out_dir, 'chain.json')
    state = json.load(open(state_path, encoding='utf-8')) if os.path.exists(state_path) else {'sources': {}, 'sellers': {}}

    def save():
        json.dump(state, open(state_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

    try:
        # 1. 利益商品ごとに出品者を集めて、せどらーかどうかを見る
        for it in items:
            asin = it['asin']
            gen = int(it.get('gen') or 0)
            if asin in state['sources']:
                continue
            if gen >= max_gen:
                print(asin, '世代', gen, 'は上限なので広げない', flush=True)
                continue
            wait(12)
            p = (call('product', {'domain': DOMAIN_JP, 'asin': asin, 'offers': 100, 'only-live-offers': 1,
                                  'stats': 1, 'history': 0}).get('products') or [{}])[0]
            offers = p.get('offers') or []
            ids = sorted({o['sellerId'] for o in offers if o.get('sellerId') and not o.get('isAmazon')})
            brand = it.get('brand') or p.get('brand') or p.get('manufacturer') or ''
            todo = [i for i in ids if i not in state['sellers']]
            if todo:
                wait(len(todo) + 1)
                info = call('seller', {'domain': DOMAIN_JP, 'seller': ','.join(todo)}).get('sellers') or {}
                for sid in todo:
                    s = info.get(sid) or {}
                    ok, why, n = judge(s, brand)
                    state['sellers'][sid] = {'name': s.get('sellerName') or '', 'sedora': ok, 'why': why,
                                             'count': n, 'from': asin, 'gen': gen + 1, 'done': False}
            state['sources'][asin] = {'sellers': ids, 'gen': gen, 'amazon': any(o.get('isAmazon') for o in offers)}
            save()
            print(asin, '出品者', len(ids), '人', flush=True)

        # 2. せどらーらしい人を、出品数が100件に近い順に調べる
        # 利益商品ごとに上位 --max-sellers 人を選び、世代の若い順・100件に近い順に調べる
        def dist(sid):
            return abs(math.log((state['sellers'][sid]['count'] or TARGET_STORE) / TARGET_STORE))
        picked = []
        for src in state['sources'].values():
            ss = [sid for sid in src['sellers'] if sid in state['sellers'] and state['sellers'][sid]['sedora'] and sid not in skip]
            for sid in sorted(ss, key=dist)[:max_sellers]:
                if sid not in picked:
                    picked.append(sid)
        cands = sorted(((sid, state['sellers'][sid]) for sid in picked), key=lambda x: (x[1]['done'], x[1].get('gen', 1), dist(x[0])))
        for sid, s in cands:
            if s['done']:
                continue
            # 扱い商品の一覧は最初の1回だけ取り、途中まで取った商品は .part.jsonl に残す（1人150件は110分に収まらないため、続きから再開する）
            if 'asinList' not in s:
                wait(15)
                info = (call('seller', {'domain': DOMAIN_JP, 'seller': sid, 'storefront': 1}).get('sellers') or {}).get(sid) or {}
                s['asinList'] = (info.get('asinList') or [])[:max_asins]
                save()
            asins = s['asinList']
            part = os.path.join(out_dir, 'seller_%s.part.jsonl' % sid)
            got = [json.loads(l) for l in open(part, encoding='utf-8')] if os.path.exists(part) else []
            have = {g.get('asin') for g in got}
            rest = [a for a in asins if a not in have]
            print(sid, s['name'], '扱い商品', len(asins), '残り', len(rest), flush=True)
            for i in range(0, len(rest), 10):
                chunk = rest[i:i + 10]
                wait(len(chunk) + 2)
                found = {q.get('asin'): q for q in call('product', {'domain': DOMAIN_JP, 'asin': ','.join(chunk), 'stats': 90,
                                                                   'history': 0}).get('products') or []}
                with open(part, 'a', encoding='utf-8') as f:
                    for a in chunk:
                        q = found.get(a) or {'asin': a, '_missing': True}
                        got.append(q)
                        f.write(json.dumps(q, ensure_ascii=False) + '\n')
                print('  %d/%d' % (len(got), len(asins)), flush=True)
            products = [g for g in got if not g.get('_missing')]
            with open(os.path.join(out_dir, 'seller_%s.csv' % sid), 'w', newline='', encoding='utf-8') as f:
                w = csv.writer(f)
                w.writerow(HEADERS)
                for p in products:
                    w.writerow(row(p))
            os.remove(part)
            s['done'] = True
            s['asins'] = len(products)
            save()
            print('  保存', len(products), '件（世代', s.get('gen', 1), '）', flush=True)
        print(json.dumps({'finished': True}, ensure_ascii=False))
    except Stop as e:
        save()
        print(json.dumps({'finished': False, 'reason': str(e)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
