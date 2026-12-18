from .cisco_iosxe import CiscoSwitch
from .snr import SnrSwitch

SNR = "snr_s5311g_48tx_poe"
CISCO = "cisco_c9200l_24p_4g_e"
MODELS = {SNR: "SNR-S5311G-48TX-POE", CISCO: "Cisco Catalyst C9200L-24P-4G-E"}
PORT_COUNTS = {SNR: 48, CISCO: 24}


def validate_config(config):
    devices = config["devices_config"]
    model = devices.get("switch_model", SNR)
    if model not in MODELS:
        raise ValueError(f"Unsupported switch model: {model}")
    for key in ("poe_switch_host", "username", "password", "enable_password"):
        value = devices.get(key, "")
        if not isinstance(value, str) or any(c in value for c in "\r\n\0"):
            raise ValueError(f"Invalid {key}")
    if not devices.get("poe_switch_host", "").strip():
        raise ValueError("PoE switch host is required")
    if model == CISCO:
        member = devices.get("stack_member", 1)
        if type(member) is not int or not 1 <= member <= 8:
            raise ValueError("Cisco stack member must be 1–8")
    ports = devices.get("ports", list(range(1, 25)) if model == SNR else [])
    if not isinstance(ports, list) or not ports:
        raise ValueError("Select at least one test port")
    if any(type(p) is not int or not 1 <= p <= PORT_COUNTS[model] for p in ports):
        raise ValueError(f"Allowed port range for {MODELS[model]} is 1–{PORT_COUNTS[model]}")
    if len(set(ports)) != len(ports):
        raise ValueError("Duplicate port numbers")
    test = config["test_config"]
    for key in ("iteration_number", "power_off_duration", "power_on_duration",
                "iteration_time_limit", "extra_time_limit"):
        if type(test.get(key)) is not int or test[key] < (1 if key == "iteration_number" else 0):
            raise ValueError(f"Invalid {key}")
    if test["iteration_time_limit"] <= test["power_on_duration"]:
        raise ValueError("Iteration time limit must exceed power on duration")
    return model, ports
