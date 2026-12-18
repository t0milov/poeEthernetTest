import logging
import os
import socket
from datetime import timedelta, datetime

import test_runner
from switches import validate_config


FORM_DATA = {
    "devices_config": {
        "poe_switch_host": "127.0.0.1",
        "username": "user",
        "password": "password",
        "ports": list(range(1, 25)),
        "device_default_ip": "192.168.1.1",
    },
    "test_config": {
        "iteration_number": 500,
        "power_off_duration": 10,
        "power_on_duration": 70,
        "iteration_time_limit": 80,
        "extra_time_limit": 300,
    },
    "debug_snr": False,
}

MODE = os.environ.get("MODE", "local")
HTTP_URL = os.environ.get("HTTP_URL", "")
LAUNCH_ID = os.environ.get("LAUNCH_ID", "local")
LOG_SOCKET_PATH = os.environ.get("LOG_SOCKET_PATH", "")
CSV_SOCKET_PATH = os.environ.get("CSV_SOCKET_PATH", "")
TIME_SOCKET_PATH = os.environ.get("TIME_SOCKET_PATH", "")


class TSystemController:
    def __init__(self, log_callback=None):
        self.local_launch_mode = MODE != "tsystem"
        self.log_callback = log_callback

        if not self.local_launch_mode:
            self.csv_writer = self.setup_writer("csv", os.getcwd() + "/out/TSYSTEM_CSV/csvData_" + str(LAUNCH_ID) + ".csv")
            self.log_writer = self.setup_writer("log", os.getcwd() + "/out/TSYSTEM_LOGS/logData_" + str(LAUNCH_ID))

            self.uds_log_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.uds_log_socket.connect(LOG_SOCKET_PATH)

            self.uds_csv_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.uds_csv_socket.connect(CSV_SOCKET_PATH)

            self.uds_time_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.uds_time_socket.connect(TIME_SOCKET_PATH)
        else:
            timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            out_dir = os.path.join(".", "out", f"data_{timestamp}")
            os.makedirs(out_dir, exist_ok=True)
            self.csv_writer = self.setup_writer("csv", os.path.join(out_dir, "csv_data.csv"))
            self.log_writer = self.setup_writer("log", os.path.join(out_dir, "log_data.txt"))

    def setup_writer(self, logger_name, log_file, level=logging.INFO):
        # A second test in the same GUI must not append to the previous run.
        logger = logging.Logger(logger_name)
        formatter = logging.Formatter("%(message)s")
        file_handler = logging.FileHandler(log_file, mode="w", encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.setLevel(level)
        logger.addHandler(file_handler)
        return logger

    def close(self):
        for writer in (self.log_writer, self.csv_writer):
            for handler in writer.handlers:
                handler.close()
        if not self.local_launch_mode:
            for sock in (self.uds_log_socket, self.uds_csv_socket, self.uds_time_socket):
                sock.close()

    def write_csv(self, data):
        self.csv_writer.info(data)

        if not self.local_launch_mode:
            self.uds_csv_socket.sendall(data.encode() + b"\n")

    def write_log(self, data):
        message = f"[ {datetime.now().strftime('%d/%m/%y - %H:%M:%S.%f')[:-3]} ] {data}"
        self.log_writer.info(message)

        if self.log_callback is not None:
            self.log_callback(message + "\n")

        if not self.local_launch_mode:
            self.uds_log_socket.sendall(message.encode() + b"\n")
        else:
            print(message)

    def write_remaining_time(self, value):
        if self.local_launch_mode:
            print(f"[ {datetime.now().strftime('%d/%m/%y - %H:%M:%S.%f')[:-3]} ] Remaining time: {timedelta(seconds=value)}")
        else:
            self.uds_time_socket.sendall(str(value).encode())

    def write_remaiming_time(self, value):
        self.write_remaining_time(value)


def run_test(stop_event=None, log_callback=None):
    main(FORM_DATA, stop_event, log_callback)


def main(config=None, stop_event=None, log_callback=None):
    config = FORM_DATA if config is None else config
    model, ports = validate_config(config)
    tsc = TSystemController(log_callback=log_callback)
    try:
        test_runner.run(config, model, ports, tsc, stop_event)
    finally:
        tsc.close()


if __name__ == "__main__":
    import json

    config_json = os.environ.get("FORM_DATA_JSON", "")
    if config_json:
        main(json.loads(config_json))
    else:
        main()
