"""Screenshot panel pages of a running `dmtrigger demo`.

usage: panel_shots.py OUTDIR DEMO_LOG route[:name] ... [--light] [--lang=ru] [--w=1440] [--h=900]
DEMO_LOG is a file with the demo output (it contains the sign-in link). Needs `pip install playwright`.
"""
import re,sys
from playwright.sync_api import sync_playwright
out,log,*rest=sys.argv[1:]
opt={a.split('=')[0]:a.split('=')[-1] for a in rest if a.startswith('--')}; routes=[a for a in rest if not a.startswith('--')]
import os; os.makedirs(out,exist_ok=True)
url,tok=re.search(r'(http://\S+?)/#token=(\S+)',open(log,encoding='utf-8').read()).groups()
with sync_playwright() as p:
    b=p.chromium.launch(); c=b.new_context(viewport={'width':int(opt.get('--w',1440)),'height':int(opt.get('--h',900))},locale='ru-RU' if opt.get('--lang')=='ru' else 'en-US')
    pg=c.new_page(); errs=[]
    pg.on('console',lambda m: errs.append(m.text) if m.type=='error' else None); pg.on('pageerror',lambda e: errs.append(str(e)))
    if '--light' in opt: pg.add_init_script("localStorage.setItem('theme','light')")
    pg.goto(f'{url}/#token={tok}'); pg.wait_for_timeout(500)
    for r in routes:
        path,_,name=r.partition(':'); pg.goto(f'{url}/#/{path}'); pg.wait_for_timeout(1100)
        pg.screenshot(path=f"{out}/{name or path.replace('/','-') or 'home'}.png")
    b.close(); print('console errors:',errs[:8])
