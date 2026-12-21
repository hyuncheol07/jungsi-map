"""대학어디가(adiga.kr) 정시 입결 자동 갱신기.

GitHub Actions가 매주 실행한다(.github/workflows/update.yml). 하는 일:
  1. 앱에 들어 있는 대학별 어디가 코드(unvCd)로 '수능위주 전형 결과' 표를 다시 받는다.
  2. 이미 있는 학과(대학·군·학과명이 같은 행)의 70%컷이 바뀌었으면 값을 고친다.
  3. 처음 보는 모집단위가 생기면 계열을 추정해 '자동 추가' 표시와 함께 넣는다.
     (기준선 data/adiga_baseline.json 에 이미 있던 단위는 일부러 뺀 것이므로 다시 넣지 않는다)
  4. 새 학년도 결과가 올라오면(예: 2027학년도 전형 결과) 그 학년도 값으로 바꾼다.
  5. 바뀐 내역을 data/changelog.md 에 적고, 페이지의 '자료 확인일'을 갱신한다.
입학처 PDF로 넣은 대학(아주·광운·숭실·한양ERICA·인하)은 자동으로 바꾸지 않는다.
"""
import datetime as dt
import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

from bs4 import BeautifulSoup

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(ROOT, 'index.html')
BASE = os.path.join(ROOT, 'data', 'adiga_baseline.json')
LOG = os.path.join(ROOT, 'data', 'changelog.md')
AJAX = 'https://www.adiga.kr/uct/acd/ade/criteriaAndResultItemNewAjax.do'
PAGE = 'https://www.adiga.kr/ucp/uvt/uni/univDetailSelection.do?menuId=PCUVTINF2000&unvCd={}&searchSyr={}'
SKIP_TITLE = ('농어촌', '기회균형', '특성화', '특수교육', '실기', '지역균형', '재외', '북한', '서해5도', '기초생활', '장애')
KST = dt.timezone(dt.timedelta(hours=9))


def fetch(unv, syr):
    data = urllib.parse.urlencode({'searchSyr': syr, 'unvCd': unv, 'tsrdCmphSlcnArtclUpCd': '40'}).encode()
    req = urllib.request.Request(AJAX, data=data, headers={
        'X-Requested-With': 'XMLHttpRequest', 'Referer': PAGE.format(unv, syr),
        'User-Agent': 'Mozilla/5.0 (jungsi-map data updater)'})
    for i in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode('utf-8', 'replace')
        except Exception as e:  # 일시 오류면 다시 시도
            err = e
            time.sleep(5 * (i + 1))
    raise err


def num(s):
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def parse(html):
    """→ (학년도, [ {gun, dept, title, cut, kor, math, tams} ])"""
    soup = BeautifulSoup(html, 'html.parser')
    year = None
    m = re.search(r'(20\d\d)학년도\s*전형\s*결과', soup.get_text(' '))
    if m:
        year = int(m.group(1))
    out = []
    for h, t in zip(soup.find_all('h5'), soup.find_all('table')):
        title = h.get_text(' ', strip=True)
        if any(k in title for k in SKIP_TITLE):
            continue
        for tr in t.find_all('tr')[3:]:
            c = [x.get_text(' ', strip=True) for x in tr.find_all(['th', 'td'])]
            if len(c) != 31:
                continue
            g = re.search(r'[가나다]', c[0])
            avg = num(c[28])
            if not g or avg is None:
                continue
            tams = [num(x) for x in c[22:28]]
            out.append({'gun': g.group(0), 'dept': c[1], 'title': title, 'cut': avg,
                        'kor': num(c[20]), 'math': num(c[21]), 'ntam': sum(1 for x in tams if x)})
    return year, out


def guess_gy(name):
    if re.search(r'자유전공|자율전공|미래융합|광역|통합|인터칼리지|학부대학', name):
        return '통합'
    if re.search(r'공학|공과|과학|수학|물리|화학|생명|바이오|의예|의학|약학|간호|치의|한의|수의|컴퓨터|소프트|인공지능|반도체|전자|전기|기계|건축|에너지|데이터|정보|IT|ICT|자연|환경|식품|농|원예|산림|스마트|보건|임상|방사선|물리치료', name):
        return '자연'
    if re.search(r'체육|스포츠|디자인|미술|음악|무용|연극|영화|예술|공연|회화|조소|공예|실용', name):
        return '예체능'
    return '인문'


def fmt(v):
    return int(v) if float(v).is_integer() else v


def main():
    dry = '--dry' in sys.argv
    html = io.open(HTML, encoding='utf-8').read()
    m = re.search(r'(const EXTRA_DEPTS=)(\[.*?\])(;\n)', html, re.S)
    rows = json.loads(m.group(2))
    base = json.load(io.open(BASE, encoding='utf-8')) if os.path.exists(BASE) else {}
    first_run = not base

    # 어디가에서 온 행만 대상 (url에 unvCd가 있는 행)
    codes = {}
    for r in rows:
        mm = re.search(r'unvCd=(\d+)', r.get('url') or '')
        if mm:
            codes.setdefault(mm.group(1), set()).add(r['uni'])

    now = dt.datetime.now(KST)
    cur_syr = 2027  # searchSyr=2027 화면이 '2026학년도 전형 결과'를 보여 준다
    changes, added, errors, year_up = [], [], [], {}
    matched = total = 0
    for unv, unis in sorted(codes.items()):
        try:
            # 다음 학년도 결과가 올라왔는지 먼저 본다
            year, items = None, []
            for syr in (now.year + 1, now.year, cur_syr):
                if syr < cur_syr:
                    continue
                y, it = parse(fetch(unv, syr))
                if it:
                    year, items = y, it
                    break
            time.sleep(1)
        except Exception as e:
            errors.append(f'{"/".join(sorted(unis))}({unv}): {e}')
            continue
        if not items:
            errors.append(f'{"/".join(sorted(unis))}({unv}): 표를 읽지 못함')
            continue

        idx = {}
        for it in items:
            idx.setdefault((it['gun'], it['dept']), []).append(it)
        mine = [r for r in rows if r['uni'] in unis and re.search(r'unvCd=' + unv, r.get('url') or '')]
        total += len(mine)
        for r in mine:
            cand = idx.get((r['gun'], r['dept']), [])
            if len(cand) > 1:  # 같은 이름이 여러 표에 있으면 기존 값과 가장 가까운 것
                cand = sorted(cand, key=lambda it: abs(it['cut'] - r['cut']))[:1]
            if len(cand) != 1:
                continue
            matched += 1
            new = cand[0]['cut']
            if year and r.get('year', 2026) != year:
                year_up[r['uni']] = year
                r['year'] = year
                r['url'] = PAGE.format(unv, cur_syr if year == 2026 else year + 1)
            if abs(new - r['cut']) > 1e-9:
                changes.append(f"{r['uni']} {r['gun']}군 {r['dept']}: {fmt(r['cut'])} → {fmt(new)}")
                r['cut'] = new
                r['note'] = re.sub(r'^(자동 갱신 [^;]*; )?', f'자동 갱신 {now:%Y-%m-%d}; ', r.get('note') or '')

        # 새 모집단위
        known = set(base.get(unv, []))
        have = {(r['gun'], r['dept']) for r in mine}
        main_uni = sorted(unis, key=len)[0]
        for it in items:
            key = f"{it['gun']}|{it['dept']}"
            if first_run or key in known or (it['gun'], it['dept']) in have:
                continue
            three = bool(it['kor'] and it['math'] and it['ntam'] >= 2)
            row = {'uni': main_uni, 'dept': it['dept'], 'gy': guess_gy(it['dept']), 'gun': it['gun'],
                   'cut': it['cut'], 'src': mine[0]['src'] if mine else 'S1', 'url': PAGE.format(unv, cur_syr),
                   'note': f"자동 추가 {now:%Y-%m-%d}; 전형: {it['title']}; 계열 추정" +
                           ('' if three else '; 3영역 평균 아님') + ('; 캠퍼스 확인 필요' if len(unis) > 1 else ''),
                   'computed': False, 'nonstd': not three, 'small': False}
            if year:
                row['year'] = year
            rows.append(row)
            added.append(f"{main_uni} {it['gun']}군 {it['dept']} {fmt(it['cut'])}")
        base[unv] = sorted({f"{it['gun']}|{it['dept']}" for it in items} | known)

    stamp = now.strftime('%Y-%m-%d')
    print(f'대상 {len(codes)}개 코드, 학과 {matched}/{total}개 대조, 변경 {len(changes)}, 추가 {len(added)}, 오류 {len(errors)}')
    for x in changes + added + errors:
        print(' ', x)
    if dry:
        return
    if len(errors) == len(codes):
        sys.exit('어디가에 접속하지 못했습니다 — 아무것도 바꾸지 않음')

    html = html[:m.start(2)] + json.dumps(rows, ensure_ascii=False, indent=0) + html[m.end(2):]
    html = re.sub(r"const DATA_CHECKED='[^']*';", f"const DATA_CHECKED='{stamp}';", html)
    io.open(HTML, 'w', encoding='utf-8', newline='\n').write(html)
    os.makedirs(os.path.dirname(BASE), exist_ok=True)
    json.dump(base, io.open(BASE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1, sort_keys=True)
    if changes or added or year_up or errors:
        lines = [f'\n## {stamp}\n']
        if year_up:
            lines.append('- 새 학년도 결과 반영: ' + ', '.join(f'{u}({y})' for u, y in sorted(year_up.items())) + '\n')
        lines += [f'- 변경: {x}\n' for x in changes] + [f'- 추가: {x}\n' for x in added] + [f'- 확인 실패: {x}\n' for x in errors]
        old = io.open(LOG, encoding='utf-8').read() if os.path.exists(LOG) else '# 자동 갱신 기록\n'
        io.open(LOG, 'w', encoding='utf-8').write(old.rstrip('\n') + '\n' + ''.join(lines))


if __name__ == '__main__':
    main()
