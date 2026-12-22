"""Optional developer-only UI validation with Node and jsdom installed."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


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
                env=dict(os.environ,TEST_base=desk.settings['base_url'],TEST_model=desk.settings['model'],TEST_key=SECRET)
                subprocess.run(['node',Path(__file__).with_name('panel.cjs'),desk.url,*sys.argv[3:]],env=env,check=True,timeout=35)
                assert len(api.tasks)==1 and api.probes==1 and not api.errors
        finally:
            api.shutdown()


if __name__ == '__main__':
    main()
