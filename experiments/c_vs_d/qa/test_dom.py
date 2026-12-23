"""Optional developer-only UI validation with Node and jsdom installed."""
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from zipfile import ZipFile


def extra_fixtures(app):
    """Place synthetic MPS files under the private fixture's instances tree."""
    with ZipFile(app) as archive:
        demo=archive.read('demo.mps')
    folder=app.parent/'data/miplib2017/instances/dom-fixtures'
    folder.mkdir()
    names=['ui-added-alpha','ui-added-beta','ui-added-gamma']
    for n,cost in zip(names,(7,8,9)):
        payload=demo.replace(b'-6 ',f'-{cost} '.encode())
        assert payload!=demo
        if n==names[1]:
            (folder/(n+'.mps.gz')).write_bytes(gzip.compress(payload,mtime=0))
        else:
            (folder/(n+'.mps')).write_bytes(payload)
    return names


def main():
    from test_office import HTTPServer, MockHandler, SECRET, fixture, running
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(('127.0.0.1', 0), MockHandler) as api:
        app=fixture(Path(tmp), Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
        api.tasks,api.errors,api.probes=[],[],0
        api.reject=api.malformed=api.source=False
        api.arrived,api.release=threading.Event(),threading.Event()
        api.release.set()
        threading.Thread(target=api.serve_forever,daemon=True).start()
        try:
            with running(app,api) as desk:
                names=extra_fixtures(app)
                env=dict(os.environ,TEST_base=desk.settings['base_url'],TEST_model=desk.settings['model'],
                         TEST_key=SECRET,TEST_extra=json.dumps(names))
                subprocess.run(['node',Path(__file__).with_name('panel.cjs'),desk.url,*sys.argv[3:]],env=env,check=True,timeout=50)
                state=desk.idle()
                added={r['instance']:r for r in state['rows'] if r.get('extra')}
                assert set(added)==set(names)
                assert all(r['ready'] and all(r.get(g) is None for g in ('A','C','D')) for r in added.values())
                for block in state['paired'].values():
                    fixed,extra=block['cohorts']['fixed'],block['cohorts']['extra']
                    assert fixed['paired']==1 and extra['pending']==len(names) and extra['paired']==0
                assert len(api.tasks)==1 and api.probes==1 and not api.errors
        finally:
            api.shutdown()


if __name__ == '__main__':
    main()
