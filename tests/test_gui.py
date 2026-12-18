import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from switches import CISCO, MODELS, SNR

try:
    import tkinter as tk
except ImportError:
    tk = None


@unittest.skipUnless(tk and (os.name == "nt" or os.environ.get("DISPLAY")), "Requires Tk display")
class WindowTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with patch.dict(os.environ, APPDATA=temp.name):
            import main
        self.path = Path(temp.name) / "last_config.json"
        self.main = main
        patcher = patch.object(main, "CONFIG_PATH", str(self.path))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = tk.Tk()

    def tearDown(self):
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def test_legacy_and_cisco_profiles(self):
        self.path.write_text(json.dumps({"devices_config": {"ports": [48], "password": "old"}}))
        gui = self.main.App(self.root)
        self.root.update()
        self.assertEqual(gui.model, SNR)
        self.assertEqual(len(gui.port_vars), 48)
        self.assertEqual(gui._config_from_ui()["devices_config"]["ports"], [48])
        self.assertTrue(gui.snr_fields[1].winfo_ismapped())
        gui.model_box.set(MODELS[CISCO])
        gui.model_box.event_generate("<<ComboboxSelected>>")
        self.root.update()
        self.assertEqual(len(gui.port_vars), 24)
        self.assertFalse(any(v.get() for v in gui.port_vars.values()))
        self.assertFalse(gui.snr_fields[1].winfo_ismapped())
        self.assertTrue(gui.cisco_fields[1].winfo_ismapped())
        self.assertEqual(gui.vars["password"].get(), "")
        self.assertEqual(gui.vars["poe_switch_host"].get(), "")
        gui.port_vars[24].set(True)
        gui.vars["poe_switch_host"].set("192.0.2.1")
        gui.vars["password"].set("secret")
        gui.vars["enable_password"].set("enableSecret")
        gui.vars["stack_member"].set("2")
        cfg = gui._config_from_ui()
        gui._save_config(cfg)
        self.assertNotIn("password", self.path.read_text())
        self.assertEqual(cfg["devices_config"]["password"], "secret")
        gui.vars["stack_member"].set("4")
        gui._load_config()
        self.assertEqual(gui.vars["stack_member"].get(), "2")
        self.assertTrue(gui.port_vars[24].get())
        gui.model_box.set(MODELS[SNR])
        gui.model_box.event_generate("<<ComboboxSelected>>")
        self.root.update()
        self.assertEqual(len(gui.port_vars), 48)
        self.assertFalse(gui.port_vars[24].get())

    def test_close_waits_for_worker(self):
        gui = self.main.App(self.root)
        finished = threading.Event()

        def worker(config, stop_event, log_callback):
            if stop_event.wait(2):
                finished.set()

        with patch.object(self.main.eth_up_down_snr, "main", worker):
            gui.start()
            self.assertTrue(gui.model_box.instate(["disabled"]))
            gui.on_close()
            self.assertTrue(self.root.winfo_exists())
            self.root.after(2500, self.root.quit)
            self.root.mainloop()
            self.assertTrue(finished.is_set())
            self.assertFalse(gui.worker_thread.is_alive())
