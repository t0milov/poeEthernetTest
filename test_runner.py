import re
import subprocess
import sys
import time

from switches import CISCO, MODELS, CiscoSwitch, SnrSwitch
from switches.telnet_client import StopRequested, SwitchError, check_stop, wait

MAC_ATTEMPTS = 3


def _ping_broadcast(host, write_log=None):
    """Keep the legacy ping before MAC learning. It is not a test of the attached devices."""
    try:
        if sys.platform == "win32":
            subprocess.run(["ping", "-n", "5", host], capture_output=True, timeout=10)
        else:
            subprocess.run(["ping", "-b", "-c", "5", host], capture_output=True, timeout=10)
    except Exception as e:
        if write_log:
            write_log(f"Ping to {host} failed: {e}")


SERIAL_LENGTH = 6


def _mac_to_serial(mac):
    parts = re.split(r"[-:]", mac)
    if len(parts) < 3:
        return "NA"

    try:
        serial_value = int("".join(parts[-3:]), 16)
    except ValueError:
        return "NA"

    return str(serial_value).zfill(SERIAL_LENGTH)


def run(config, model, ports, tsc, stop_event=None):
    devices = config["devices_config"]
    driver = CiscoSwitch if model == CISCO else SnrSwitch
    switch = driver(devices, stop_event, tsc.write_log, config.get("debug_snr", False))
    tsc.write_log(f"{MODELS[model]} via Telnet: {[switch.interface(p) for p in ports]}")
    tsc.write_csv("#,param|dev," + ",".join(f"dev_{p}" for p in ports) + ",")
    completed = False
    try:
        check_stop(stop_event)
        serials = _precheck(switch, ports, config["test_config"], tsc, stop_event)
        if serials is None:
            return
        _iterations(switch, ports, config["test_config"], serials, tsc, stop_event)
        check_stop(stop_event)
        completed = True
    except StopRequested:
        tsc.write_log("Stop requested, ending test")
    except Exception as exc:
        tsc.write_log(f"Test failed: {exc}")
        raise
    finally:
        if not completed and model == CISCO:
            try:
                switch.restore()
            except SwitchError as exc:
                tsc.write_log(str(exc))
                raise


def _precheck(switch, ports, test, tsc, stop_event):
    tsc.write_log("Pre-check: clearing MAC address table on selected ports")
    switch.clear_dynamic_macs(ports)
    tsc.write_log("Pre-check: enabling PoE on selected ports")
    switch.set_poe(ports, True)
    duration = test["power_on_duration"]
    tsc.write_log(f"Pre-check: waiting {duration} sec for devices to boot")
    wait(duration, stop_event)
    _ping_broadcast(switch.host, tsc.write_log)

    for attempt in range(1, MAC_ATTEMPTS + 1):
        check_stop(stop_event)
        tsc.write_log(f"Pre-check: MAC check attempt {attempt}/{MAC_ATTEMPTS}")
        macs = switch.read_macs(ports)
        missing = [p for p in ports if not macs.get(p)]
        if not missing:
            break
        tsc.write_log(f"Pre-check: ports without MAC: {missing}")
        if attempt < MAC_ATTEMPTS:
            wait(10, stop_event)

    device_ip = switch.devices.get("device_default_ip", "")
    if missing and switch.allow_isolation and device_ip:
        tsc.write_log(f"Recovering MACs via {device_ip}:23. Isolating ports {ports}")
        macs.update(switch.recover_macs(ports, missing, device_ip))
        missing = [p for p in ports if not macs.get(p)]
    if missing:
        if not switch.allow_isolation:
            tsc.write_log("Ethernet isolation disabled for this switch")
        tsc.write_log(f"Pre-check failed: no MAC for ports {missing}. Test aborted.")
        return None

    serials = {p: _mac_to_serial(macs[p]) for p in ports}
    tsc.write_csv("sn,serial," + ",".join(serials.values()) + ",")
    tsc.write_log("Port serial numbers: " + ", ".join(f"{p}:{sn}" for p, sn in serials.items()))
    return serials


def _iterations(switch, all_ports, test, port_serials, tsc, stop_event):
    iteration_number = test["iteration_number"]
    power_off_duration = test["power_off_duration"]
    power_on_duration = test["power_on_duration"]
    iteration_time_limit = test["iteration_time_limit"]
    extra_time_limit = test["extra_time_limit"]
    extra_monitor_ports = {}
    permanently_excluded_ports = set()
    port_up_totals = {p: 0 for p in all_ports}

    for iteration_index in range(iteration_number):
        check_stop(stop_event)
        iteration_started_at = time.monotonic()
        tsc.write_log(f"=== Iteration {iteration_index + 1}/{iteration_number} ===")
        extra_fmt = "[" + ", ".join(f"{p}({port_serials.get(p, 'NA')})" for p in sorted(extra_monitor_ports.keys())) + "]"
        tsc.write_log(f"Extra monitor ports: {extra_fmt}")
        excluded_fmt = "[" + ", ".join(f"{p}({port_serials.get(p, 'NA')})" for p in sorted(permanently_excluded_ports)) + "]"
        tsc.write_log(f"Permanently excluded: {excluded_fmt}")

        ports_to_cycle = [
            p for p in all_ports
            if p not in extra_monitor_ports and p not in permanently_excluded_ports
        ]

        if ports_to_cycle:
            tsc.write_log(f"Enabling ports: {ports_to_cycle}")
            switch.set_poe(ports_to_cycle, True)

            if iteration_index > 0:
                tsc.write_log(f"Waiting {power_on_duration} sec for devices to boot")
                wait(power_on_duration, stop_event)
        else:
            tsc.write_log("No ports to cycle (all in extra monitor or excluded)")

        check_duration = iteration_time_limit - power_on_duration
        check_start = time.monotonic()

        ports_to_check = set(ports_to_cycle) | set(extra_monitor_ports.keys())
        ports_confirmed_up = set()

        tsc.write_log(f"Checking ports for {check_duration} sec: {sorted(ports_to_check)}")

        while time.monotonic() - check_start < check_duration:
            check_stop(stop_event)
            remaining_to_check = ports_to_check - ports_confirmed_up
            if not remaining_to_check:
                tsc.write_log("All ports are up, stopping check early")
                break

            ports_confirmed_up.update(switch.read_link_states(remaining_to_check))
            wait(2, stop_event)

        failed_ports = ports_to_check - ports_confirmed_up

        for port_id in list(extra_monitor_ports.keys()):
            if port_id in ports_confirmed_up:
                tsc.write_log(f"Port {switch.interface(port_id)} recovered, removing from extra monitor")
                del extra_monitor_ports[port_id]

        for port_id in failed_ports:
            if port_id in ports_to_cycle:
                tsc.write_log(f"Port {switch.interface(port_id)} failed, adding to extra monitor")
                extra_monitor_ports[port_id] = iteration_started_at

        now = time.monotonic()
        for port_id in list(extra_monitor_ports.keys()):
            elapsed = now - extra_monitor_ports[port_id]
            if elapsed > extra_time_limit:
                tsc.write_log(
                    f"Port {switch.interface(port_id)} exceeded extra_time_limit "
                    f"({elapsed:.0f}s > {extra_time_limit}s), permanently excluding"
                )
                permanently_excluded_ports.add(port_id)
                del extra_monitor_ports[port_id]

        status_values = ",".join("UP" if p in ports_confirmed_up else "DOWN" for p in all_ports)
        tsc.write_csv(f"{iteration_index + 1},status,{status_values},")

        for p in ports_confirmed_up:
            port_up_totals[p] += 1

        total_values = ",".join(str(port_up_totals[p]) for p in all_ports)
        tsc.write_csv(f",total,{total_values},")

        ports_to_power_off = [p for p in ports_to_cycle if p in ports_confirmed_up]
        if ports_to_power_off:
            tsc.write_log(f"Disabling ports: {ports_to_power_off}")
            switch.set_poe(ports_to_power_off, False)

        if len(permanently_excluded_ports) == len(all_ports):
            tsc.write_log("All ports permanently excluded, stopping test")
            break

        if iteration_index < iteration_number - 1:
            tsc.write_log(f"Sleeping {power_off_duration} sec before next iteration")
            wait(power_off_duration, stop_event)

    # Итоговая таблица по "плохим" устройствам (у которых было меньше успешных итераций, чем всего итераций)
    bad_ports = [p for p in all_ports if port_up_totals.get(p, 0) < iteration_number]
    tsc.write_log("Bad devices")
    if not bad_ports:
        tsc.write_log("No bad devices detected")
    else:
        tsc.write_csv("bad_devices,#,port,sn,successful_iterations,")
        for idx, p in enumerate(sorted(bad_ports), start=1):
            sn = port_serials.get(p, "NA")
            success = port_up_totals.get(p, 0)
            tsc.write_log(f"#{idx} | port: {p} | SN: {sn} | Total: {success}")
            tsc.write_csv(f"{idx},{p},{sn},{success},")
