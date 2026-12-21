import sys
from pathlib import Path
import unittest
from unittest import mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'gentoo'))
import input_server as ai

class DetectionTests(unittest.TestCase):
    def test_linux_distribution_is_runtime_detected(self):
        for name in ('Gentoo Linux','Calculate Linux','Ubuntu','Example Distribution'):
            with mock.patch.object(ai.platform,'system',return_value='Linux'), mock.patch.object(ai.platform,'freedesktop_os_release',return_value={'NAME':name}):
                self.assertEqual(ai.detected_os(),name)

    def test_runtime_fallback_and_invalid_fields(self):
        with mock.patch.object(ai.platform,'system',return_value='Linux'), mock.patch.object(ai.platform,'freedesktop_os_release',side_effect=OSError):
            self.assertEqual(ai.detected_os(),'Linux')
        with mock.patch.object(ai.platform,'system',return_value='Windows'):
            self.assertEqual(ai.detected_os(),'Windows')
        with mock.patch.object(ai.platform,'system',return_value='Linux'), mock.patch.object(ai.platform,'freedesktop_os_release',return_value={'NAME':'<script>'}):
            self.assertIsNone(ai.detected_os())

    def test_remote_worker_os_is_not_inferred_from_label(self):
        self.assertEqual(ai.observed_worker_os({'cpu':'url','nvidia':'url','amd':'url','windows':'url','mac':'url'},'Calculate Linux'),
                         {'cpu':'Calculate Linux','nvidia':'Calculate Linux','amd':'Calculate Linux','windows':None,'mac':None})

if __name__=='__main__':unittest.main()
