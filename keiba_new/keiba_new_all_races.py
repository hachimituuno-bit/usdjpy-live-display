#!/usr/bin/env python3
"""新方式の全36レース収集・係数0.5採点。旧方式ファイルは読み書きしない。"""
import argparse, json, re, sys, time
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from bs4 import BeautifulSoup
import requests
from keiba_old_discovery_reference import race_links, race_metadata
from keiba_history_extraction_fixed import extract
from keiba_backtest import score, similarity, run_value

JST=timezone(timedelta(hours=9))
BASE=Path('keiba_new_results')
VENUES=('福島','東京','京都','札幌','函館','新潟','中山','中京','阪神','小倉')

def condition(soup, rid):
    """JRA出馬表のrace_header領域のみを読み、当該レースの条件を確認する。"""
    # ページ全体は過去走や別レースの条件が混在するため使用しない。
    header = soup.select_one('div.race_header')
    if header is None:
        raise ValueError(f'{rid}: race_header領域が見つかりません')
    # 障害レースを平地として誤判定しない。判定はレースタイトル部で行う。
    title_node = soup.select_one('div.race_header div.race_title')
    title_text = title_node.get_text(' ', strip=True) if title_node else header.get_text(' ', strip=True)
    if '障害' in title_text:
        raise ValueError(f'{rid}: 障害レースは平地用モデルの対象外')
    course_node = soup.select_one('div.race_header .cell.course')
    course_text = course_node.get_text(' ', strip=True) if course_node else ''
    m = re.search(r'([\d,]{3,5})\s*メートル\s*（\s*(芝|ダート)', course_text)
    if not m:
        raise ValueError(f'{rid}: race_headerから芝ダート・距離を確認できません')
    distance = int(m.group(1).replace(',', ''))
    if not 800 <= distance <= 4000:
        raise ValueError(f'{rid}: 距離が範囲外です {distance}')
    return ('芝' if m.group(2) == '芝' else 'ダート', distance)

def rank_new(horses, venue, surface, distance, day):
    if not 2<=len(horses)<=18 or len({h['horse_number'] for h in horses})!=len(horses):
        raise ValueError('出走馬の重複または不足')
    ranked=[]
    for h in horses:
        valid=[]
        for r in h['runs']:
            rd=date.fromisoformat(r['date'].replace('/','-'))
            if rd>=day: raise ValueError('対象日以降の過去走混入')
            if '障害' not in r.get('raw_text',''):
                valid.append((rd,r))
        valid.sort(key=lambda x:x[0],reverse=True)
        valid=[r for _,r in valid[:5]]
        # データ不足の馬は順位付けしない
        if not valid or any(run_value(r) is None for r in valid):
            ranked.append({'horse_number':h['horse_number'],'horse_name':h['horse_name'],'form_score':None,'rank':None})
            continue
        numer=denom=0.0
        for i,r in enumerate(valid):
            fit=similarity(r,venue,surface,distance)
            weight=(0.8**i)*(1+0.5*(0.5 if fit is None else fit))
            numer+=weight*run_value(r);denom+=weight
        ranked.append({'horse_number':h['horse_number'],'horse_name':h['horse_name'],'form_score':round(100*numer/denom,2),'rank':None})
    eligible=sorted((h for h in ranked if h['form_score'] is not None),key=lambda h:(-h['form_score'],h['horse_number']))
    for i,h in enumerate(eligible,1):h['rank']=i
    return ranked

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--date',default='',help='YYYY-MM-DD (blank=today JST)')
    ap.add_argument('--delay',type=float,default=1.0)
    a=ap.parse_args();day=date.fromisoformat(a.date) if a.date else datetime.now(JST).date()
    if day<datetime.now(JST).date():raise ValueError('過去日の新規予想は禁止。過去日については自動再取得できません')
    BASE.mkdir(exist_ok=True)
    summary={'date':day.isoformat(),'mode':'auto','status':'FAILED','predicted':[],'held':[],'failed':[],'source':'JRA公式サイト','coefficient':0.5}
    try:
        ids,errors=race_links(day)
        summary['discovery_errors']=errors
        # 開催場ごとに1R〜12Rの完全性を厳密に要求
        by_venue={}
        for rid,url in ids.items():
            venue={'01':'札幌','02':'函館','03':'福島','04':'新潟','05':'東京','06':'中山','07':'中京','08':'京都','09':'阪神','10':'小倉'}.get(rid[2:4])
            if venue:by_venue.setdefault(venue,{})[int(rid[-2:])]=(rid,url)
        # 不足したレースは保留として扱い、取得できたレースは予想を続行する。
        if len(by_venue)!=3 or any(set(races)!=set(range(1,13)) for races in by_venue.values()):
            print('PARTIAL_DISCOVERY', [(v,len(r)) for v,r in by_venue.items()], flush=True)
        session=requests.Session();session.headers.update({'User-Agent':'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36','Accept-Language':'ja-JP,ja;q=0.9','Referer':'https://www.jra.go.jp/'})
        for venue in VENUES:
            if venue not in by_venue:continue
            for n in range(1,13):
                entry=by_venue[venue].get(n)
                if not entry:
                    reason='出馬表リンクを取得できませんでした'
                    summary['held'].append({'race':f'{venue}{n}R','reason':reason})
                    print('HOLD',venue,n,'R',reason,flush=True)
                    continue
                rid,url=entry
                try:
                    if datetime.now(JST).date()>day:raise ValueError('対象日が過去になりました')
                    response=session.get(url,timeout=30);response.raise_for_status();response.encoding='cp932'  # JRAはShift_JIS固定。apparent_encodingはページにより誤判定し文字化け→日付検証失敗になる(2026-12-05実測: 36件中4件)
                    soup=BeautifulSoup(response.text,'html.parser')
                    v,num=race_metadata(soup,day,rid,venue)
                    surface,distance=condition(soup,rid)
                    horses=extract(response.text)
                    ranked=rank_new(horses,venue,surface,distance,day)
                    scored_count=sum(h['rank'] is not None for h in ranked)
                    hold_reason='過去走データ不足（評価可能な馬が3頭未満）' if scored_count<3 else None
                    data={'race_date':day.isoformat(),'venue':venue,'race_number':n,'race_id':rid,'surface':surface,'distance_m':distance,'horses':ranked,'coefficient':0.5,'hold_reason':hold_reason}
                    dest=BASE/f'{venue}_{n:02d}R';dest.mkdir(exist_ok=True)
                    (dest/'prediction.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
                    if hold_reason:
                        summary['held'].append({'race_id':rid,'race':f'{venue}{n}R','reason':hold_reason})
                        print('HOLD',venue,n,'R',hold_reason,flush=True)
                    else:
                        summary['predicted'].append(f'{venue}{n}R')
                        print('OK',venue,n,'R',surface,distance,'m',flush=True)
                except ValueError as e:
                    if '障害レースは平地用モデルの対象外' in str(e):
                        reason='障害レース（平地モデル対象外）'
                        dest=BASE/f'{venue}_{n:02d}R';dest.mkdir(exist_ok=True)
                        data={'race_date':day.isoformat(),'venue':venue,'race_number':n,'race_id':rid,'horses':[],'coefficient':0.5,'hold_reason':reason}
                        (dest/'prediction.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
                        summary['held'].append({'race_id':rid,'race':f'{venue}{n}R','reason':reason})
                        print('HOLD',venue,n,'R',reason,flush=True)
                    else:
                        summary['held'].append({'race_id':rid,'race':f'{venue}{n}R','reason':str(e)})
                        print('HOLD',rid,str(e),flush=True)
                except Exception as e:
                    summary['held'].append({'race_id':rid,'race':f'{venue}{n}R','reason':str(e)})
                    print('HOLD',rid,str(e),flush=True)
                time.sleep(max(0.5,a.delay))
        summary['status']='COMPLETE_WITH_HOLDS' if len(summary['predicted'])+len(summary['held'])==36 and not summary['failed'] else 'PARTIAL'
    except Exception as e:
        summary['failed'].append({'error':str(e)})
        summary['status']='PARTIAL'
        print('DISCOVERY_ERROR',str(e),flush=True)
    finally:
        (BASE/'run_summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
        print('SUMMARY',json.dumps(summary,ensure_ascii=False),flush=True)
        print(f"RACE_COUNTS predicted={len(summary['predicted'])} held={len(summary['held'])} failed={len(summary['failed'])} discovered={len(ids) if 'ids' in locals() else 0}", flush=True)
        if not summary['predicted']:
            print('ERROR: 予想できたレースは0件です。自動投稿を停止します。', flush=True)
    # 予想0件は記事を送信せず、次回の再試行に委ねる。
    return 0 if summary['predicted'] else 1
if __name__=='__main__':
    try:sys.exit(main())
    except Exception as e:print('ERROR',e,file=sys.stderr);sys.exit(1)
