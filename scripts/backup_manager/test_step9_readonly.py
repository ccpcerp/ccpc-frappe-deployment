import unittest
from pathlib import Path
from unittest.mock import patch
import ccpc_step9_readonly as m

SITE=Path('/var/lib/docker/volumes/sites/_data')
PATHS={'sites':SITE,'docker':Path('/var/lib/docker'),'host':Path('/'),'backup':Path('/backups')}

def line(num, dev, point, root='/', fs='ext4'):
    return f'{num} 1 {dev} {root} {point} rw,relatime - {fs} /dev/fixture rw\n'

class StorageTests(unittest.TestCase):
    def test_shared(self):
        d=dict.fromkeys(PATHS,'8:1')
        r=m.storage(m.mounts(line(1,'8:1','/')),PATHS,d)
        self.assertFalse(r['dedicated_topology_candidate'])
        self.assertEqual(r['shared_with'],['backup','docker','host'])
        self.assertFalse(r['remount_authorized'])
    def test_dedicated_candidate_only(self):
        d=dict.fromkeys(PATHS,'8:1');d['sites']='8:2'
        r=m.storage(m.mounts(line(1,'8:1','/')+line(2,'8:2',SITE)),PATHS,d)
        self.assertTrue(r['dedicated_topology_candidate'])
        self.assertFalse(r['remount_authorized'])
    def test_alias_nested_subtree(self):
        d=dict.fromkeys(PATHS,'8:1');d['sites']='8:2'
        parent=line(1,'8:1','/')
        for rows in (parent+line(2,'8:2',SITE)+line(3,'8:2','/alias'),
                     parent+line(2,'8:2',SITE)+line(3,'0:44',SITE/'private'),
                     parent+line(2,'8:2',SITE,root='/subtree')):
            self.assertFalse(m.storage(m.mounts(rows),PATHS,d)['dedicated_topology_candidate'])
    def test_wrong_host_never_loads(self):
        with patch.object(m.sys,'argv',['probe',m.SCOPE]),patch.object(m.socket,'gethostname',return_value='ccpcerpserver'),patch.object(m,'load') as load:
            with self.assertRaises(RuntimeError): m.main()
            load.assert_not_called()
    def test_escaped_path(self):
        r=m.mounts(line(2,'8:2',r'/path\040space'))
        self.assertEqual(r[0]['point'],Path('/path space'))

if __name__=='__main__': unittest.main()
