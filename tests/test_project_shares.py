from hashlib import sha256
from uuid import uuid4
from types import SimpleNamespace
import sqlite3
from fastapi import FastAPI
from fastapi.testclient import TestClient
from server.project_shares import router, SCHEMA

def test_read_grant_revoke(tmp_path,monkeypatch):
    owner,a,b,outsider = map(str,[uuid4() for i in range(4)])
    path=tmp_path/'grants.sqlite'
    for name,value in [('OWNER',owner),('DB',str(path)),('OBJECTS',str(tmp_path))]:
        monkeypatch.setenv('EP_PROJECT_SHARE_'+name,value)
    payload=b'MYF test fixture'
    digest=sha256(payload).hexdigest()
    (tmp_path/digest).write_bytes(payload)
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.execute("insert into projects values ('v1')")
        db.executemany("insert into members values (?)",[(a,),(b,)])
        db.execute("insert into files values ('v1','roi','roi.pdf',?,?)",(digest,len(payload)))
    app=FastAPI()
    @app.middleware('http')
    async def fixture_identity(req,call):
        if 'fixture-user' in req.headers:
            req.state.identity=SimpleNamespace(user_id=req.headers['fixture-user'])
        return await call(req)
    app.include_router(router)
    c=TestClient(app)
    base='/api/project-shares/v1'
    def as_user(u):return {'fixture-user':u}
    assert c.get(base+'/files').status_code==401
    for u in [outsider,'local:process','local:http','env:owner']:
        assert c.put(base+'/grants/'+a,headers=as_user(u)).status_code==403
    for u in [a,b]:
        grant=base+'/grants/'+u
        assert c.put(grant,headers=as_user(owner)).json()=={'changed':True}
        assert c.put(grant,headers=as_user(owner)).json()=={'changed':False}
        assert c.get(base+'/files',headers=as_user(u)).json()[0]['digest']==digest
        assert c.get(base+'/files/roi',headers=as_user(u)).content==payload
    assert c.get(base+'/files/roi',headers=as_user(outsider)).status_code==404
    assert c.delete(base+'/grants/'+a,headers=as_user(owner)).status_code==200
    assert c.get(base+'/files/roi',headers=as_user(a)).status_code==404
    assert c.get(base+'/files/roi',headers=as_user(b)).content==payload
    with sqlite3.connect(path) as db:
        assert db.execute('select count(*) from events').fetchone()[0]==5
