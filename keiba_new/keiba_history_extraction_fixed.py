"""JRA公式出馬表からの過去走抽出。出力形式はYahoo!競馬版と同一。

JRAの出馬表(div#syutsuba の table.basic)は、1行に馬番・馬名と
前走/前々走/3走前/4走前のセル(td.past)を持つ。Yahoo版の5走ではなく
最大4走までしか載らないため、採点は最大4走で行われる(不足分は
従来どおり「評価可能な過去走」の範囲で処理される)。
"""
import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

DEFAULT_URL = 'https://www.jra.go.jp/JRADB/accessD.html?CNAME=pw01dde0106202605010120261205/2E'
VENUES = '札幌 函館 福島 新潟 東京 中山 中京 京都 阪神 小倉'.split()


def _parse_run(raw):
    """過去走セル1件分のテキストを、従来と同じ dict 形式に変換する。"""
    m = re.search(r'(\d{4})年(\d{1,2})月(\d{1,2})日', raw)
    if not m:
        return None
    date_str = f'{int(m.group(1))}/{int(m.group(2)):02d}/{int(m.group(3)):02d}'
    rest = raw[m.end():]
    finish = re.search(r'(\d{1,2})\s*着', rest)
    field = re.search(r'(\d{1,2})\s*頭', rest)
    venue = re.search(r'^\s*(' + '|'.join(VENUES) + r')', rest)
    # 芝・ダート表記を厳密に確認。障害・不明は推測しない。
    course = re.search(r'(\d{3,4})\s*(芝|ダ)', rest)
    return {
        'date': date_str,
        'finish': int(finish.group(1)) if finish else None,
        'field_size': int(field.group(1)) if field else None,
        'venue': venue.group(1) if venue else None,
        'surface': ('芝' if course.group(2) == '芝' else 'ダート') if course else None,
        'distance_m': int(course.group(1)) if course else None,
        'raw_text': raw,
    }


def extract(html):
    soup = BeautifulSoup(html, 'html.parser')
    table = soup.select_one('div#syutsuba table.basic')
    if table is None:
        raise ValueError('JRA出馬表の馬柱テーブルが見つかりません。HTMLを保存して構造を確認してください。')
    rows = table.select('tr')[1:]
    if not rows:
        raise ValueError('出走馬の行がありません。')
    result = []
    for row in rows:
        num = row.select_one('td.num')
        name = row.select_one('td.horse .name a')
        if num is None or name is None:
            raise ValueError('馬番または馬名が取得できません。')
        num_text = num.get_text(strip=True)
        # 馬番が数字でない(未確定の '-' や空欄)場合は、誤った予想をせず例外にする。
        if not re.fullmatch(r'\d{1,2}', num_text) or not name.get_text(' ', strip=True):
            raise ValueError('馬番または馬名が取得できません。')
        runs = []
        for cell in row.select('td.past'):
            raw = cell.get_text(' ', strip=True)
            if not raw:
                continue
            run = _parse_run(raw)
            if run:
                runs.append(run)
        result.append({'horse_number': int(num_text),
                       'horse_name': name.get_text(' ', strip=True), 'runs': runs[:5]})
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--url', default=DEFAULT_URL)
    p.add_argument('--html', help='ローカルHTMLで試す場合')
    p.add_argument('--output', default='keiba_history_extraction_test.json')
    a = p.parse_args()
    if a.html:
        html = Path(a.html).read_text(encoding='utf-8')
    else:
        parsed = urlparse(a.url)
        if parsed.scheme != 'https' or parsed.hostname != 'www.jra.go.jp' or not re.fullmatch(r'/JRADB/accessD\.html', parsed.path):
            p.error('www.jra.go.jp の出馬表URLだけを指定してください。')
        r = requests.get(a.url, timeout=25, headers={'User-Agent': 'Mozilla/5.0', 'Accept-Language': 'ja-JP,ja;q=0.9',
                                                     'Referer': 'https://www.jra.go.jp/'})
        r.raise_for_status()
        r.encoding = 'cp932'  # JRAはShift_JIS固定(apparent_encodingの誤判定対策)
        html = r.text
    data = extract(html)
    Path(a.output).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    runs = [run for horse in data for run in horse['runs']]
    complete = sum(run['surface'] is not None and run['distance_m'] is not None and run['venue'] is not None for run in runs)
    print(f'出走馬: {len(data)}頭 / 過去走: {len(runs)}件 / 距離・芝ダート・競馬場の3項目取得: {complete}件')
    print(f'結果: {a.output}')
    if complete != len(runs):
        print('注意: 未取得項目があります。推測で補完せず、JSONのraw_textを確認してください。')


if __name__ == '__main__':
    main()
