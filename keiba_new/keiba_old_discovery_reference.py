"""JRA公式サイトの出馬表リンク発見・検証。検証できないデータでは予想しない。

Yahoo!競馬版からの変更点:
- 発見方法: JRAトップページと「今週の開催」ページに掲載される出馬表リンク
  (JRADBのCNAME付きURL)を種にし、出馬表ページ内の開催・レース選択リンクを
  たどって対象日の全レースを集める。CNAME末尾の2文字はサーバー側で検証される
  ため、URLの推測・組み立てはしない(誤った末尾ではパラメータエラーになる
  ことを2026-12-05に実測で確認済み)。
- rid は従来と同じ10桁形式(YY+競馬場コード2桁+回2桁+日2桁+レース番号2桁)を
  CNAMEから合成して使うため、呼び出し側(keiba_new_all_races.py)の
  競馬場コード対応表やレース番号の取り出しはそのまま使える。
"""
import argparse, json, re, sys
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo
import requests
from bs4 import BeautifulSoup

VENUES = ('札幌', '函館', '福島', '新潟', '東京', '中山', '中京', '京都', '阪神', '小倉')
CODES = {'01': '札幌', '02': '函館', '03': '福島', '04': '新潟', '05': '東京',
         '06': '中山', '07': '中京', '08': '京都', '09': '阪神', '10': '小倉'}
SEEDS = ('https://www.jra.go.jp/', 'https://www.jra.go.jp/keiba/thisweek/')
DENMA_RE = re.compile(r'/JRADB/accessD\.html\?CNAME=(pw01dde\d{22})/([0-9A-Fa-f]{2})')
OUT = Path('keiba_production_results')

S = requests.Session()
S.headers.update({'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36',
                  'Accept-Language': 'ja-JP,ja;q=0.9', 'Referer': 'https://www.jra.go.jp/'})

def get(url):
    u = urlparse(url)
    if u.scheme != 'https' or u.hostname != 'www.jra.go.jp':
        raise ValueError('Unexpected URL ' + url)
    r = S.get(url, timeout=30)
    r.raise_for_status()
    r.encoding = 'cp932'  # JRAはShift_JIS固定(apparent_encodingの誤判定対策)
    return BeautifulSoup(r.text, 'html.parser')

def parse_cname(body):
    """CNAME本体(29文字): pw01dde + 01 + 競馬場2桁 + 年4桁 + 回2桁 + 日2桁 + レース2桁 + 日付8桁。"""
    if len(body) != 29 or not body.startswith('pw01dde'):
        return None
    try:
        venue_code = body[9:11]
        year = int(body[11:15]); kai = int(body[15:17]); nichime = int(body[17:19])
        race = int(body[19:21])
        day = date(int(body[21:25]), int(body[25:27]), int(body[27:29]))
    except ValueError:
        return None
    if venue_code not in CODES or not 1 <= race <= 12:
        return None
    return {'venue_code': venue_code, 'venue': CODES[venue_code], 'year': year,
            'kai': kai, 'nichime': nichime, 'race': race, 'date': day}

def synthetic_rid(info):
    return f"{info['year'] % 100:02d}{info['venue_code']}{info['kai']:02d}{info['nichime']:02d}{info['race']:02d}"

def harvest(soup):
    """ページ内の全出馬表リンクを {CNAME本体: (info, URL)} で返す。"""
    out = {}
    for a in soup.select('a[href]'):
        m = DENMA_RE.search(a['href'])
        if not m:
            continue
        info = parse_cname(m.group(1))
        if info:
            out[m.group(1)] = (info, urljoin('https://www.jra.go.jp/', a['href']))
    return out

def race_links(day):
    """対象日の全レースの出馬表URLを、JRAが掲載しているリンクだけから発見する。

    出馬表ページの上部には同じ週末の全開催(土日両日・全競馬場)の1Rリンクと、
    その開催の全12レースへのリンクがある。種リンクからたどり、対象日の
    開催ごとに12レースそろうまで展開する。
    """
    found = {}
    errors = []
    # 土曜⇔日曜のペア日は同じ出馬表ページ内に相互リンクがあるため展開の種に使える。
    if day.weekday() == 5:
        pair = day + timedelta(days=1)
    elif day.weekday() == 6:
        pair = day - timedelta(days=1)
    else:
        pair = day
    wanted = {day, pair}
    known = {}
    for url in SEEDS:
        try:
            for body, value in harvest(get(url)).items():
                if value[0]['date'] in wanted:
                    known.setdefault(body, value)
        except Exception as e:
            errors.append(f'{url}: {e}')
    fetched = set()
    for _ in range(10):
        groups = {}
        for info, _u in known.values():
            if info['date'] == day:
                key = (info['venue_code'], info['kai'], info['nichime'])
                groups.setdefault(key, set()).add(info['race'])
        incomplete = {k for k, races in groups.items() if races != set(range(1, 13))}
        if groups and not incomplete:
            break
        # 対象日の不完全な開催を優先し、無ければ未取得の既知リンクを開いて展開する。
        target = None
        for info, u in known.values():
            if u in fetched:
                continue
            key = (info['venue_code'], info['kai'], info['nichime'])
            if info['date'] == day and key in incomplete:
                target = u
                break
        if target is None:
            for info, u in known.values():
                if u not in fetched:
                    target = u
                    break
        if target is None:
            break
        fetched.add(target)
        try:
            for body, value in harvest(get(target)).items():
                if value[0]['date'] in wanted:
                    known.setdefault(body, value)
        except Exception as e:
            errors.append(f'{target}: {e}')
    for info, u in known.values():
        if info['date'] == day:
            found[synthetic_rid(info)] = u
    errors.append(f'Diagnostics: denma_links={len(known)}, target_races={len(found)}')
    return found, errors

def race_metadata(soup, day, rid, expected_venue=''):
    """rid(合成10桁)から競馬場・レース番号を取り出し、出馬表ページの
    race_headerに印刷された日付と競馬場名で検証する。"""
    venue = CODES.get(rid[2:4])
    try:
        number = int(rid[-2:])
    except ValueError:
        number = 0
    if not venue or not 1 <= number <= 12:
        raise ValueError('Invalid race ID ' + rid)
    if expected_venue and venue != expected_venue:
        raise ValueError('Venue mismatch ' + rid)
    header = soup.select_one('div.race_header')
    header_text = header.get_text(' ', strip=True) if header else ''
    if not re.search(rf'{day.year}年\s*{day.month}月\s*{day.day}日', header_text):
        raise ValueError('Race date not confirmed on entry page ' + rid)
    if venue not in header_text:
        raise ValueError('Venue not confirmed on entry page ' + rid)
    title = soup.title.get_text(' ', strip=True) if soup.title else ''
    if '出馬表' not in title:
        raise ValueError('Not verified as an entry page ' + rid)
    return venue, number

def main():
    ap = argparse.ArgumentParser(description='JRA公式の出馬表リンク発見のみ(予想・投稿なし)')
    ap.add_argument('--date', default='', help='YYYY-MM-DD (blank=today JST)')
    a = ap.parse_args()
    day = date.fromisoformat(a.date) if a.date else datetime.now(ZoneInfo('Asia/Tokyo')).date()
    ids, errors = race_links(day)
    print(f'{day}: {len(ids)} races')
    for rid in sorted(ids):
        print(rid, ids[rid])
    for e in errors:
        print('NOTE', e)
    return 0 if ids else 1

if __name__ == '__main__':
    sys.exit(main())
