import json
import subprocess
import sys
import unittest

from accept import group_members, stop


class OwnedProcessCleanup(unittest.TestCase):
    def test_server_is_stopped_after_leader_has_exited(self):
        code='''import os,time
child=os.fork()
if child:
    print(child,flush=True)
    os._exit(0)
time.sleep(60)
'''
        leader=subprocess.Popen([sys.executable,'-c',code],stdout=subprocess.PIPE,text=True,start_new_session=True)
        child=int(leader.stdout.readline());leader.wait(timeout=3)
        try:
            self.assertTrue(any(x['pid']==child and x['state']!='Z' for x in group_members(leader.pid)))
            receipt=stop(leader)
            self.assertNotEqual(receipt['status'],'failed')
            self.assertFalse(any(x['state'] not in ['Z','X'] for x in group_members(leader.pid)))
        finally:
            stop(leader)
            leader.stdout.close()


if __name__=='__main__':unittest.main()
