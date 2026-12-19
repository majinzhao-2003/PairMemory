"""Check snapshot storage with a temporary database and six fictitious messages."""
import copy
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import store as s
raw=(ROOT / 'app/demo.json').read_bytes()
doc=json.loads(raw)
evidence=[]
def check(name,cond):
    if not cond:
        raise AssertionError(name)
    evidence.append(name)
    print('PASS',name)
print(sys.version, sqlite3.sqlite_version)
with tempfile.TemporaryDirectory() as t:
    db=Path(t)/'test.sqlite'
    s.init(db)
    with s.connect(db) as c: print('FTS5',s.has_index(c))
    check('首次导入 6 条',s.ingest(db,raw,'json')['added']==6)
    check('相同文件重复导入 0 新增、6 重复',{k:v for k,v in s.ingest(db,raw,'json').items() if k in ('added','duplicates','skipped','repeated')}==dict(added=0,duplicates=6,skipped=0,repeated=True))
    with s.connect(db) as c:
        exact=s.find(c,'植物园南门',exact=True)
        check('精确查找植物园南门定位小满原话',len(exact)==1 and exact[0]['who']=='小满' and '下午三点' in exact[0]['text'])
        hits=s.related(c,'最后约在哪里？')
        check('问题召回含阿禾改约原文',any('改去植物园' in h['text'] and h['who']=='阿禾' for h in hits))
    future=copy.deepcopy(doc)
    future['messages'].append(dict(future['messages'][-1],content='新补记录',timestamp=1741538980))
    x=s.ingest(db,s.packed(future),'json')
    check('跨批次补录 1 新增、6 重复',x['added']==1 and x['duplicates']==6)
    another=copy.deepcopy(doc)
    another['members'][1]['platformId']='third'
    for m in another['messages']:
        if m['sender']=='demo-b': m['sender']='third'
    try:s.ingest(db,s.packed(another),'json')
    except s.Problem as e:check('拒绝另一对联系人','另一对' in str(e))
    else:raise AssertionError('pair')
    future['messages'].append(dict(future['messages'][-1],content='不能写入'))
    future['messages'].append(dict(future['messages'][-1],sender='third'))
    try:s.ingest(db,s.packed(future),'json')
    except s.Problem as e:check('未知发信人触发整批回滚','第三人' in str(e) and s.snapshot(db,'both')['stats']['total']==7)
    else:raise AssertionError('third')
    check('补充 TXT 和 MD 资料',all(s.ingest(db,('测试'+ext).encode(),ext)['added']==1 for ext in ['txt','md']))
    with s.connect(db) as c:
        s.note(c,'both','a','共同')
        s.note(c,'a','a','仅甲')
        s.note(c,'b','b','仅乙')
        s.post(c,'both','a','共同对话')
        s.post(c,'a','a','甲对话')
        s.post(c,'b','b','乙对话')
    s.init(db)
    check('重新打开数据库保留数据',s.snapshot(db,'both')['stats']['total']==9)
    check('按范围查询记忆与对话',all({x['body'] for x in s.snapshot(db,k)['notes']}==v and [x['body'] for x in s.snapshot(db,k)['posts']]==[p] for k,v,p in [('both',{'共同'},'共同对话'),('a',{'共同','仅甲'},'甲对话'),('b',{'共同','仅乙'},'乙对话')]))
    with s.connect(db) as c:
        s.note(c,'a','a','修正',replaces=2)
    check('替换后旧记忆退出活动列表',{x['body'] for x in s.snapshot(db,'a')['notes']}=={'共同','修正'})
    try:
        with s.connect(db) as c:s.note(c,'b','b','越界',replaces=4)
    except s.Problem: check('跨范围替换被拒绝',True)
    else:raise AssertionError('scope')
print('TOTAL',len(evidence))
