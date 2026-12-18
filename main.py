import json
import os
import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox

import eth_up_down_snr
from switches import CISCO, MODELS, PORT_COUNTS, SNR, validate_config


def _get_config_path():
    base_dir = os.environ.get("APPDATA") or os.path.expanduser("~")
    cfg_dir = os.path.join(base_dir, "EthUpDownSnr")
    os.makedirs(cfg_dir, exist_ok=True)
    return os.path.join(cfg_dir, "last_config.json")


CONFIG_PATH = _get_config_path()
MAX_LOG_LINES = 3000


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("PoE Ethernet Test · Telnet")
        self.closing = False
        self.root.geometry("900x700")

        self.worker_thread = None
        self.stop_event = threading.Event()
        self.log_queue = queue.Queue()

        self._build_ui()
        self._load_config()
        self._poll_logs()

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)

        form = ttk.LabelFrame(main, text="Config", padding=10)
        form.pack(fill="x")

        self.vars = {
            "poe_switch_host": tk.StringVar(value="10.1.65.230"),
            "username": tk.StringVar(value="infitest"),
            "password": tk.StringVar(value=""),
            "enable_password": tk.StringVar(value=""),
            "stack_member": tk.StringVar(value="1"),
            "device_default_ip": tk.StringVar(value="192.168.1.1"),
            "iteration_number": tk.StringVar(value="500"),
            "power_off_duration": tk.StringVar(value="10"),
            "power_on_duration": tk.StringVar(value="70"),
            "iteration_time_limit": tk.StringVar(value="80"),
            "extra_time_limit": tk.StringVar(value="300"),
        }

        self.debug_snr_var = tk.BooleanVar(value=False)

        form.columnconfigure(0, weight=1)
        form.columnconfigure(1, weight=1)
        left = ttk.Frame(form)
        left.grid(row=0, column=0, sticky="nw", padx=(0, 14))
        right = ttk.Frame(form)
        right.grid(row=0, column=1, sticky="nw")
        ttk.Label(left, text="Switch model").grid(row=0, column=0, sticky="w")
        self.model_box = ttk.Combobox(left, values=list(MODELS.values()), state="readonly", width=32)
        self.model_box.grid(row=0, column=1, sticky="w", pady=4)
        self.model_box.bind("<<ComboboxSelected>>", self._change_model)
        self._add_row(left, 1, "PoE switch host", "poe_switch_host")
        self._add_row(left, 2, "Username", "username")
        self._add_row(left, 3, "Password", "password", show="*")
        self.cisco_fields = (
            *self._add_row(left, 4, "Enable password", "enable_password", show="*"),
            *self._add_row(left, 5, "Stack member", "stack_member"),
        )
        self.snr_fields = self._add_row(left, 4, "Device default IP", "device_default_ip")

        self._add_row(right, 0, "Iterations", "iteration_number")
        self._add_row(right, 1, "Power off duration (sec)", "power_off_duration")
        self._add_row(right, 2, "Power on duration (sec)", "power_on_duration")
        self._add_row(right, 3, "Iteration time limit (sec)", "iteration_time_limit")
        self._add_row(right, 4, "Extra time limit (sec)", "extra_time_limit")
        ttk.Checkbutton(right, text="Debug Telnet output", variable=self.debug_snr_var).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=4)
        self.notice = ttk.Label(form, wraplength=820)
        self.notice.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.ports_frame = ttk.LabelFrame(main, padding=10)
        self.ports_frame.pack(fill="x", pady=(10, 0))
        self._select_model(SNR, range(1, 49))

        buttons = ttk.Frame(main)
        buttons.pack(fill="x", pady=(10, 0))

        self.start_btn = ttk.Button(buttons, text="Start", command=self.start)
        self.start_btn.pack(side="left")

        self.stop_btn = ttk.Button(buttons, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=(8, 0))

        logs_frame = ttk.LabelFrame(main, text="Logs", padding=6)
        logs_frame.pack(fill="both", expand=True, pady=(10, 0))

        self.log_text = tk.Text(logs_frame, height=12, wrap="word")
        self.log_text.configure(state="disabled")
        self.log_text.pack(side="left", fill="both", expand=True)

        scrollbar = ttk.Scrollbar(logs_frame, orient="vertical", command=self.log_text.yview)
        scrollbar.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=scrollbar.set)

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _add_row(self, parent, row, label, key, show=None):
        caption = ttk.Label(parent, text=label)
        caption.grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
        entry = ttk.Entry(parent, textvariable=self.vars[key], width=24, show=show or "")
        entry.grid(row=row, column=1, sticky="ew", pady=4)
        return caption, entry

    def _change_model(self, event):
        model = list(MODELS)[self.model_box.current()]
        if model != self.model:
            for key in ("poe_switch_host", "username", "password", "enable_password"):
                self.vars[key].set("")
            self.vars["stack_member"].set("1")
            self._select_model(model, [])

    def _select_model(self, model, selected):
        self.model = model
        self.model_box.current(list(MODELS).index(model))
        for field in self.cisco_fields + self.snr_fields:
            field.grid_remove()
        for field in (self.cisco_fields if model == CISCO else self.snr_fields):
            field.grid()
        self.notice.configure(text=(
            "Cisco · MAC isolation disabled. Select test ports only. Do not use with Cisco-powered devices."
            if model == CISCO else
            "SNR · MAC recovery temporarily isolates all selected ports when Device default IP is set."
        ))
        count = PORT_COUNTS[model]
        self.ports_frame.configure(text=f"Test ports (1–{count})")
        for child in self.ports_frame.winfo_children():
            child.destroy()
        self.port_vars = {}
        for idx in range(count):
            port = idx + 1
            var = tk.BooleanVar(value=port in selected)
            self.port_vars[port] = var
            cb = ttk.Checkbutton(self.ports_frame, text=str(port), variable=var)
            cb.grid(row=idx // 12, column=idx % 12, sticky="w", padx=4, pady=2)

    def _config_from_ui(self):
        try:
            selected_ports = [p for p, v in self.port_vars.items() if v.get()]
            config = {
                "devices_config": {
                    "switch_model": self.model,
                    "poe_switch_host": self.vars["poe_switch_host"].get().strip(),
                    "username": self.vars["username"].get().strip(),
                    "password": self.vars["password"].get(),
                    "ports": selected_ports,
                },
                "test_config": {
                    "iteration_number": int(self.vars["iteration_number"].get()),
                    "power_off_duration": int(self.vars["power_off_duration"].get()),
                    "power_on_duration": int(self.vars["power_on_duration"].get()),
                    "iteration_time_limit": int(self.vars["iteration_time_limit"].get()),
                    "extra_time_limit": int(self.vars["extra_time_limit"].get()),
                },
                "debug_snr": bool(self.debug_snr_var.get()),
            }
            devices = config["devices_config"]
            if self.model == CISCO:
                devices["enable_password"] = self.vars["enable_password"].get()
                devices["stack_member"] = int(self.vars["stack_member"].get())
            else:
                devices["device_default_ip"] = self.vars["device_default_ip"].get().strip()
        except ValueError:
            raise ValueError("Numeric fields must be valid integers.")
        validate_config(config)
        return config

    def _load_config(self):
        if not os.path.exists(CONFIG_PATH):
            return

        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            return

        devices = data.get("devices_config", {})
        test = data.get("test_config", {})

        model = devices.get("switch_model", SNR)
        if model not in MODELS:
            self._select_model(SNR, [])
            messagebox.showerror("Invalid config", f"Unsupported switch model: {model}")
            return
        ports = devices.get("ports", list(range(1, 49)) if model == SNR else [])
        if (not isinstance(ports, list)
                or any(type(p) is not int or not 1 <= p <= PORT_COUNTS[model] for p in ports)
                or len(set(ports)) != len(ports)):
            messagebox.showerror("Invalid config", "Check the saved port selection.")
            ports = []
        self._select_model(model, ports)
        if model == CISCO:
            self.vars["poe_switch_host"].set("")
            self.vars["username"].set("")
        keys = ("stack_member",) if model == CISCO else ("password", "device_default_ip")
        for key in ("poe_switch_host", "username") + keys:
            if key in devices:
                self.vars[key].set(str(devices[key]))
        for key in ("iteration_number", "power_off_duration", "power_on_duration",
                    "iteration_time_limit", "extra_time_limit"):
            if key in test:
                self.vars[key].set(str(test[key]))

        debug_snr = data.get("debug_snr")
        if isinstance(debug_snr, bool):
            self.debug_snr_var.set(debug_snr)

    def _save_config(self, config):
        devices = config["devices_config"]
        if devices["switch_model"] == CISCO:
            saved = {k: v for k, v in devices.items() if k not in ("password", "enable_password")}
            config = dict(config, devices_config=saved)
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
                json.dump(config, fh, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def start(self):
        if self.worker_thread is not None and self.worker_thread.is_alive():
            return

        try:
            config = self._config_from_ui()
        except ValueError as e:
            messagebox.showerror("Invalid input", str(e))
            return

        self._save_config(config)

        self.stop_event.clear()
        self._append_log("Starting test...\n")

        self.worker_thread = threading.Thread(
            target=self._run_test_thread,
            args=(config,),
            daemon=True,
        )
        self.worker_thread.start()

        self.model_box.configure(state="disabled")
        for cb in self.ports_frame.winfo_children():
            cb.configure(state="disabled")
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")

    def _run_test_thread(self, config):
        try:
            eth_up_down_snr.main(
                config,
                stop_event=self.stop_event,
                log_callback=self.log_queue.put,
            )
        except Exception as e:
            self.log_queue.put(f"\nError: {e}\n")
        finally:
            self.log_queue.put("\nProcess finished.\n")
            self.log_queue.put(None)

    def _reset_buttons(self):
        self.model_box.configure(state="readonly")
        for cb in self.ports_frame.winfo_children():
            cb.configure(state="normal")
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")

    def stop(self):
        if self.worker_thread is None or not self.worker_thread.is_alive():
            return

        self._append_log("Stopping test...\n")
        self.stop_event.set()

    def _poll_logs(self):
        try:
            while True:
                line = self.log_queue.get_nowait()
                if line is None:
                    self._reset_buttons()
                    if self.closing:
                        self.root.destroy()
                        return
                else:
                    self._append_log(line)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_logs)

    def _append_log(self, text):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text)
        # Keep only the last MAX_LOG_LINES lines to avoid slowdowns
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            self.log_text.delete("1.0", f"{line_count - MAX_LOG_LINES + 1}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def on_close(self):
        if self.worker_thread is not None and self.worker_thread.is_alive():
            self.closing = True
            self.stop()
            return
        self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
