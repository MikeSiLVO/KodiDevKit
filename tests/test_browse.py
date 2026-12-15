"""Tests for browsing Kodi's virtual file system over JSON-RPC."""

import importlib
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_hover  # noqa: F401  installs the sublime stubs and the KodiDevKit package

commands = importlib.import_module("KodiDevKit.commands")
Command = commands.KodidevkitBrowseKodiVfsCommand


class TestBrowseKodiVfs(unittest.TestCase):
    """What the user gets after picking a folder to browse."""

    def setUp(self):
        """Set up a command whose dialogs and panels are recorded and timers run at once."""
        self.dialogs, self.panels = [], []
        for patch in (mock.patch.object(commands.sublime, "set_timeout", lambda fn, *_: fn()),
                      mock.patch.object(commands.sublime, "message_dialog", self.dialogs.append, create=True)):
            patch.start()
            self.addCleanup(patch.stop)
        self.command = Command.__new__(Command)
        self.command.window = mock.Mock(show_quick_panel=lambda **kw: self.panels.append(kw["items"]))

    def pick(self, reply):
        """Pick the video library with Kodi's answer mocked, and wait for the worker thread."""
        self.command.nodes = [["video", "library://video/"]]
        with mock.patch.object(commands.kodi, "request", return_value=reply):
            Command.on_done(self.command, 0).join()

    def test_listed_folder_opens_its_contents(self):
        """A folder Kodi lists opens as a panel of its entries, an empty one included."""
        self.pick({"result": {"files": [{"label": "Movies", "file": "library://video/movies/"}]}})
        self.pick({"result": {"files": [], "limits": {"total": 0}}})
        self.assertEqual(self.panels, [[["Movies", "library://video/movies/"]], []])
        self.assertEqual(self.dialogs, [])

    def test_unreachable_kodi_or_error_reply_explains_itself(self):
        """A dialog names the folder Kodi did not list, on no reply or an error reply."""
        self.pick(None)
        self.pick({"error": {"code": -32602, "message": "Invalid params."}})
        self.assertEqual(self.panels, [])
        self.assertEqual(len(self.dialogs), 2)
        self.assertTrue(all("Kodi did not list library://video/." in d for d in self.dialogs))


if __name__ == "__main__":
    unittest.main()
