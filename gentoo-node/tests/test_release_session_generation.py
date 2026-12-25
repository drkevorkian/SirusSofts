"""Offline loopback proofs of retiring actual live/control token generations."""
import base64
import json
import importlib.util
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dashboard
import dashboard_live
import dashboard_health

spec=importlib.util.spec_from_file_location("diagnostic",Path(__file__).resolve().parents[1]/"diagnose-websocket.py")
diagnostic=importlib.util.module_from_spec(spec);spec.loader.exec_module(diagnostic)


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.auth=Path(self.tmp.name)/"dashboard.auth"
        self.password="synthetic-session-passphrase"
        self.record=dashboard.make_hash(self.password)
        self.auth.write_text(self.record);self.auth.chmod(0o600)

    def server(self):
        server=dashboard.ThreadingHTTPServer(("127.0.0.1",0),dashboard.Handler)
        dashboard.configure_auth(server,self.record,self.auth)
        server.config={"node_id":"gentoo-home"}
        server.db="/not-used"
        server.live_state=dashboard_live.LiveState()
        server.live_slots=threading.BoundedSemaphore(4)
        server.control_lock=threading.Lock()
        server.used_control_tokens={}
        server.live_state.publish({"type":"snapshot","metrics":{},"jobs":[]})
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        def close():
            server.shutdown();server.server_close();thread.join(timeout=3)
        self.addCleanup(close)
        return server

    def request(self,server,method,path,*,auth=True,token=None):
        host="sirussofts.com"
        headers={"Host":host,"Origin":"https://"+host}
        if auth:headers["Authorization"]="Basic "+base64.b64encode(("admin:"+self.password).encode()).decode()
        body=None
        if token is not None:
            headers["X-Sirus-Control-Token"]=token
            headers["Content-Type"]="application/json"
            body=b'{}'
        conn=HTTPConnection("127.0.0.1",server.server_port,timeout=3)
        try:
            conn.request(method,path,body=body,headers=headers)
            response=conn.getresponse()
            return response.status,response.read()
        finally:conn.close()

    def test_real_handler_old_tokens_refused_after_new_instance(self):
        first=self.server()
        self.assertEqual(self.request(first,"GET","/live-token",auth=False)[0],401)
        status,raw=self.request(first,"GET","/live-token")
        self.assertEqual(status,200)
        old=json.loads(raw)
        # Constructor plus configure_auth are the same startup path used by main().
        second=self.server()
        self.assertNotEqual(first.secret,second.secret)
        self.assertEqual(first.password_record,second.password_record)
        self.assertFalse(dashboard_live.verify_token(second.secret,old["token"]))
        ok,detail=diagnostic.probe("127.0.0.1",second.server_port,"/live",old["token"],encrypted=False)
        self.assertFalse(ok);self.assertIn("403",detail)
        self.assertFalse(dashboard_live.verify_token("process-control:"+second.secret,old["control_token"]))
        with patch.object(dashboard.process_actions,"execute") as execute:
            code,_=self.request(second,"POST","/process/control",token=old["control_token"])
            self.assertEqual(code,403);execute.assert_not_called()
        self.assertEqual(self.request(second,"GET","/live-token",auth=False)[0],401)
        code,body=self.request(second,"GET","/live-token")
        self.assertEqual(code,200)
        self.assertTrue(dashboard_live.verify_token(second.secret,json.loads(body)["token"]))
        self.assertTrue(dashboard_health.websocket_selftest(second.server_port,auth_file=self.auth)[0])

    def test_legacy_password_hash_cannot_sign_new_generation(self):
        server=self.server()
        old=dashboard_live.new_token(self.record)
        self.assertFalse(dashboard_live.verify_token(server.secret,old))
        self.assertEqual(self.auth.read_text(),self.record)
        epoch=self.auth.with_suffix(".session")
        self.assertEqual(epoch.stat().st_mode&0o777,0o600)
        self.assertEqual(dashboard_live.current_session_secret(self.auth),server.secret)

    def test_private_epoch_missing_or_linked_fails_closed(self):
        with self.assertRaises(OSError):dashboard_live.current_session_secret(self.auth)
        target=self.auth.with_suffix(".session")
        outside=target.with_name("unrelated");outside.write_text("x"*64)
        target.symlink_to(outside)
        with self.assertRaises(OSError):dashboard_live.new_session_secret(self.record,self.auth)
        self.assertEqual(outside.read_text(),"x"*64)


if __name__=="__main__":unittest.main()
