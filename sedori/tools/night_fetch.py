# -*- coding: utf-8 -*-
"""夜中に Keepa のトークンの回復を待ちながら商品を取り、朝のリサーチ用の CSV を2つ作る（夜の定期作業用）。

使い方（リポジトリの一番上で）:
    python3 -u sedori/tools/night_fetch.py <フォルダ> [--until 04:05] [--max-minutes 110] [--rise 100] [--food 100]
出力: <フォルダ>/rise.csv（値上がり商品）、<フォルダ>/food.csv（食品・飲料・お酒。日曜は全カテゴリー）、<フォルダ>/state.json（途中の記録）
最後に {"finished": ..., "rise": 取れた数, "food": 取れた数, "foodCategory": ...} を出す。

きっかけ（2026-12-24 利用者の依頼「夜中に調べて、朝にまとめて報告する形に」）:
- トークンは上限60・1分に1回復。朝の1回だけでは約35件しか調べられないため、夜中に待ちながら取る。
- 待つ間はこのプログラムだけが動くので、Claude の利用枠はほとんど使わない。
- 値上がり商品を先に取り、残りを食品に使う。--until（日本時間）で止め、朝の出品者の確認と問屋の判定にトークンを残す。
- バックグラウンドの作業は1回2時間までなので --max-minutes で止まる。同じコマンドをもう一度実行すれば続きから取る。
- 件数（100件ずつ）と時刻は実務担当の目安。
"""
import csv
import datetime
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from keepa_fetch import call, row, HEADERS, SELECTION, RISE_SELECTION, FOOD_CATEGORY, DOMAIN_JP  # noqa: E402

JST = datetime.timezone(datetime.timedelta(hours=9))
PER_PAGE = 100
FINDER_COST = 11  # 検索1回（100件まで）
CHUNK = 10
# 一巡するページ数（1ページ100件。2026-12-24 の件数: 値上がり約2,300件、食品約6,500件）
PAGES = {'rise': 20, 'food': 60, 'all': 100}


def arg(args, name, default):
    return args[args.index(name) + 1] if name in args else default


def safe_call(path, params):
    """通信の失敗は少し待ってやり直す（夜中に人が見ていないため）。"""
    for i in range(5):
        try:
            return call(path, params)
        except (OSError, ValueError) as e:
            print('通信をやり直します:', type(e).__name__, file=sys.stderr)
            time.sleep(30 * (i + 1))
    raise SystemExit('Keepa につながりません')


def wait_tokens(need, end):
    """必要なトークンがたまるまで待つ。終わりの時刻を過ぎるなら False。"""
    while datetime.datetime.now(JST) < end:
        left = safe_call('token', {}).get('tokensLeft', 0)
        if left >= need:
            return True
        time.sleep(min(60 * (need - left), 600))
    return False


def main():
    args = sys.argv[1:]
    if not args:
        sys.exit('出力するフォルダを指定してください')
    folder = args[0]
    os.makedirs(folder, exist_ok=True)
    now = datetime.datetime.now(JST)
    h, m = map(int, arg(args, '--until', '04:05').split(':'))
    until = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if until <= now:
        until += datetime.timedelta(days=1)
    end = min(until, now + datetime.timedelta(minutes=int(arg(args, '--max-minutes', 110))))

    path = os.path.join(folder, 'state.json')
    if os.path.exists(path):
        state = json.load(open(path, encoding='utf-8'))
    else:
        day = until.date()  # 朝の日付で決める
        kind = 'all' if day.weekday() == 6 else 'food'
        state = {'foodCategory': kind, 'jobs': [
            {'name': 'rise', 'kind': 'rise', 'take': int(arg(args, '--rise', 100)), 'page': day.toordinal() % PAGES['rise'], 'asins': None, 'done': 0},
            {'name': 'food', 'kind': kind, 'take': int(arg(args, '--food', 100)), 'page': day.toordinal() % PAGES[kind], 'asins': None, 'done': 0},
        ]}

    def save():
        json.dump(state, open(path, 'w', encoding='utf-8'), ensure_ascii=False)

    stopped = False
    for job in state['jobs']:
        out = os.path.join(folder, job['name'] + '.csv')
        if job['asins'] is None:
            if not wait_tokens(FINDER_COST, end):
                stopped = True
                break
            sel = dict(RISE_SELECTION if job['kind'] == 'rise' else SELECTION, page=job['page'], perPage=PER_PAGE)
            if job['kind'] == 'food':
                sel['rootCategory'] = [FOOD_CATEGORY]
            job['asins'] = (safe_call('query', {'domain': DOMAIN_JP, 'selection': json.dumps(sel)}).get('asinList') or [])[:job['take']]
            # 条件に合う商品が減って、そのページに商品がないとき（2026-12-29 に値上がりの20ページ目で起きた）は、半分のページで取り直す
            while not job['asins'] and job['page'] > 0:
                if not wait_tokens(FINDER_COST, end):
                    stopped = True
                    break
                job['page'] //= 2
                sel['page'] = job['page']
                job['asins'] = (safe_call('query', {'domain': DOMAIN_JP, 'selection': json.dumps(sel)}).get('asinList') or [])[:job['take']]
            if stopped:
                job['asins'] = None  # 続きを動かしたときに、もう一度探す
                save()
                break
            with open(out, 'w', newline='', encoding='utf-8') as f:
                csv.writer(f).writerow(HEADERS)
            save()
        while job['done'] < len(job['asins']):
            chunk = job['asins'][job['done']:job['done'] + CHUNK]
            if not wait_tokens(len(chunk), end):
                stopped = True
                break
            data = safe_call('product', {'domain': DOMAIN_JP, 'asin': ','.join(chunk), 'stats': 90, 'history': 0})
            with open(out, 'a', newline='', encoding='utf-8') as f:
                w = csv.writer(f)
                for p in data.get('products') or []:
                    w.writerow(row(p))
            job['done'] += len(chunk)
            save()
        if stopped:
            break
    # 止める時刻（--until）になったときも終わりとする。朝の作業は、取れたぶんだけで進める
    finished = not stopped or datetime.datetime.now(JST) >= until
    result = {'finished': finished, 'foodCategory': state['foodCategory']}
    result.update({j['name']: j['done'] for j in state['jobs']})
    result.update({j['name'] + 'Page': j['page'] for j in state['jobs']})
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
