#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Raspberry Pi health checks for 360 Monitoring.

Returned metric groups include:
- board identity and Raspberry Pi generation flags
- OS detection and version fields for Raspberry Pi OS / Raspbian
- reboot state, SSH/VNC service state, and available bus/interface counts
- USB, Wi-Fi, Bluetooth, LAN, screen, SPI, GPIO, I2C, UART, and fan metrics
- throttling, memory split, and board voltage readings

Availability fields indicate whether a check could be performed; state fields
carry the actual numeric result.
"""

import io
import os
import glob
import re
import subprocess

try:
	plugins = __import__("plugins")
except ImportError:
	class _BasePlugin(object):
		def execute(self):
			return self.run()

	class _PluginsModule(object):
		BasePlugin = _BasePlugin

	plugins = _PluginsModule()


THROTTLE_FLAGS = {
	0: "under_voltage_now",
	1: "arm_frequency_capped_now",
	2: "currently_throttled_now",
	3: "soft_temperature_limit_now",
	16: "under_voltage_has_occurred",
	17: "arm_frequency_capped_has_occurred",
	18: "throttling_has_occurred",
	19: "soft_temperature_limit_has_occurred",
}

OS_RELEASE_PATH = "/etc/os-release"
RPI_ISSUE_PATH = "/etc/rpi-issue"
REBOOT_REQUIRED_PATHS = ("/run/reboot-required", "/var/run/reboot-required")
REBOOT_REQUIRED_PKGS_PATHS = ("/run/reboot-required.pkgs", "/var/run/reboot-required.pkgs")
SPI_CONFIG_PATHS = ("/boot/config.txt", "/boot/firmware/config.txt")
DISPLAY_STATUS_ROOT = "/sys/class/drm"
NETWORK_ROOT = "/sys/class/net"


def _read_text_file(path):
	try:
		with io.open(path, "r", encoding="utf-8", errors="ignore") as handle:
			return handle.read().strip("\x00\n\r ")
	except Exception:
		return None


def _run_command(command):
	try:
		process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
		output, _error = process.communicate()
	except Exception:
		return None

	if not output:
		return None

	if not isinstance(output, str):
		try:
			output = output.decode("utf-8", "ignore")
		except Exception:
			output = str(output)

	output = output.strip()
	return output or None


def _read_key_value_file(path):
	content = _read_text_file(path)
	if not content:
		return {}

	data = {}
	for line in content.splitlines():
		parts = line.split("=", 1)
		if len(parts) != 2:
			continue
		key = parts[0].strip()
		value = parts[1].strip().strip('"')
		data[key] = value
	return data


def _safe_int(value, default=0):
	try:
		return int(value)
	except Exception:
		return default


def _read_usb_devices():
	result = {
		"available": 0,
		"count": 0,
		"storage": 0,
		"hid": 0,
		"hub": 0,
		"network": 0,
		"other": 0,
	}
	sysfs_root = "/sys/bus/usb/devices"
	if not os.path.isdir(sysfs_root):
		return result

	for entry in sorted(os.listdir(sysfs_root)):
		path = os.path.join(sysfs_root, entry)
		if not os.path.isdir(path):
			continue

		vendor = _read_text_file(os.path.join(path, "idVendor"))
		product = _read_text_file(os.path.join(path, "idProduct"))
		if not vendor or not product:
			continue

		result["count"] += 1
		class_code = _read_text_file(os.path.join(path, "bDeviceClass"))
		if class_code == "08":
			result["storage"] += 1
		elif class_code == "03":
			result["hid"] += 1
		elif class_code == "09":
			result["hub"] += 1
		elif class_code == "e0":
			result["network"] += 1
		else:
			result["other"] += 1

	result["available"] = 1
	return result


def _is_wired_interface(name):
	return name != "lo" and not os.path.isdir(os.path.join(NETWORK_ROOT, name, "wireless"))


def _read_wifi_state():
	result = {
		"available": 0,
		"count": 0,
		"up": 0,
	}
	root = NETWORK_ROOT
	if not os.path.isdir(root):
		return result

	for name in os.listdir(root):
		path = os.path.join(root, name)
		if not os.path.isdir(path):
			continue
		if os.path.isdir(os.path.join(path, "wireless")):
			result["count"] += 1
			operstate = _read_text_file(os.path.join(path, "operstate"))
			if operstate == "up":
				result["up"] += 1

	result["available"] = 1 if result["count"] or result["up"] else 0
	return result


def _read_bluetooth_state():
	result = {
		"available": 0,
		"count": 0,
		"up": 0,
	}
	root = "/sys/class/bluetooth"
	if not os.path.isdir(root):
		return result

	for name in os.listdir(root):
		path = os.path.join(root, name)
		if not os.path.isdir(path):
			continue
		if not name.startswith("hci"):
			continue
		result["count"] += 1
		power_state = _read_text_file(os.path.join(path, "power", "control"))
		operstate = _read_text_file(os.path.join(path, "operstate"))
		if power_state == "on" or operstate == "up":
			result["up"] += 1

	result["available"] = 1 if result["count"] or result["up"] else 0
	return result


def _read_lan_state():
	result = {
		"available": 0,
		"count": 0,
		"up": 0,
	}
	root = "/sys/class/net"
	if not os.path.isdir(root):
		return result

	for name in os.listdir(root):
		path = os.path.join(root, name)
		if not os.path.isdir(path) or not _is_wired_interface(name):
			continue
		result["count"] += 1
		operstate = _read_text_file(os.path.join(path, "operstate"))
		carrier = _read_text_file(os.path.join(path, "carrier"))
		if operstate == "up" or carrier == "1":
			result["up"] += 1

	result["available"] = 1 if result["count"] or result["up"] else 0
	return result


def _read_screen_state():
	result = {
		"available": 0,
		"count": 0,
		"connected": 0,
		"fb": 0,
	}
	root = DISPLAY_STATUS_ROOT
	if os.path.isdir(root):
		for name in os.listdir(root):
			path = os.path.join(root, name)
			status_path = os.path.join(path, "status")
			if not os.path.isdir(path) or not os.path.isfile(status_path):
				continue
			result["count"] += 1
			if _read_text_file(status_path) == "connected":
				result["connected"] += 1

	if os.path.isdir("/sys/class/graphics/fb0"):
		result["fb"] = 1

	result["available"] = 1 if result["count"] or result["fb"] else 0
	return result


def _read_os_state():
	result = {
		"available": 0,
		"is_raspbian": 0,
		"version_major": 0,
		"version_minor": 0,
	}
	data = _read_key_value_file(OS_RELEASE_PATH) if os.path.isfile(OS_RELEASE_PATH) else {}
	issue = _read_text_file(RPI_ISSUE_PATH) or ""
	combined = " ".join(
		[
			data.get("ID", ""),
			data.get("ID_LIKE", ""),
			data.get("NAME", ""),
			data.get("PRETTY_NAME", ""),
			issue,
		]
	).lower()

	if any(token in combined for token in ("raspbian", "raspberry pi os", "raspberrypios")):
		result["is_raspbian"] = 1

	version = data.get("VERSION_ID", "")
	match = re.match(r"^(\d+)(?:\.(\d+))?", version)
	if match:
		result["version_major"] = _safe_int(match.group(1))
		if match.group(2):
			result["version_minor"] = _safe_int(match.group(2))
		result["available"] = 1
	elif result["is_raspbian"]:
		result["available"] = 1

	return result


def _read_reboot_state():
	result = {
		"available": 0,
		"pending": 0,
		"packages": 0,
	}
	for path in REBOOT_REQUIRED_PATHS:
		if os.path.exists(path):
			result["pending"] = 1
			result["available"] = 1
			break
	for path in REBOOT_REQUIRED_PKGS_PATHS:
		if os.path.isfile(path):
			content = _read_text_file(path)
			if content:
				result["packages"] = len([line for line in content.splitlines() if line.strip()])
				result["available"] = 1
			break
	return result


def _service_state(service_names):
	result = {
		"available": 0,
		"enabled": 0,
		"running": 0,
	}
	for service in service_names:
		enabled = _run_command(["systemctl", "is-enabled", service])
		active = _run_command(["systemctl", "is-active", service])
		if enabled in ("enabled", "static", "indirect"):
			result["enabled"] = 1
		if active == "active":
			result["running"] = 1
		if enabled or active:
			result["available"] = 1
	return result


def _read_service_bundle(service_names):
	state = _service_state(service_names)
	return state["available"], state["enabled"], state["running"]


def _read_spi_state():
	result = {
		"available": 0,
		"enabled": 0,
		"device_count": 0,
	}
	if glob.glob("/dev/spidev*"):
		result["device_count"] = len(glob.glob("/dev/spidev*"))
		result["enabled"] = 1
		result["available"] = 1

	for path in SPI_CONFIG_PATHS:
		content = _read_text_file(path)
		if not content:
			continue
		if "dtparam=spi=on" in content.replace(" ", "").lower():
			result["enabled"] = 1
			result["available"] = 1
			break

	return result


def _read_gpio_state():
	chips = glob.glob("/dev/gpiochip*")
	return {
		"available": 1 if chips else 0,
		"chip_count": len(chips),
	}


def _read_i2c_state():
	devices = glob.glob("/dev/i2c-*")
	return {
		"available": 1 if devices else 0,
		"device_count": len(devices),
	}


def _read_uart_state():
	devices = glob.glob("/dev/ttyAMA*") + glob.glob("/dev/ttyS*")
	return {
		"available": 1 if devices else 0,
		"device_count": len(devices),
	}


def _read_fan_state():
	rpm_values = []
	for path in glob.glob("/sys/class/hwmon/hwmon*/fan*_input"):
		value = _read_text_file(path)
		if not value:
			continue
		try:
			rpm_values.append(int(value))
		except Exception:
			continue

	result = {
		"available": 1 if rpm_values else 0,
		"count": len(rpm_values),
		"rpm_min": min(rpm_values) if rpm_values else 0,
		"rpm_max": max(rpm_values) if rpm_values else 0,
		"rpm_avg": int(sum(rpm_values) / len(rpm_values)) if rpm_values else 0,
	}
	return result


def _detect_board_info():
	info = {
		"is_pi": 0,
		"is_pi5": 0,
		"revision": 0,
	}

	for path in (
		"/proc/device-tree/model",
		"/sys/firmware/devicetree/base/model",
	):
		model = _read_text_file(path)
		if model:
			info["is_pi"] = 1
			if "raspberry pi 5" in model.lower():
				info["is_pi5"] = 1
			break

	cpuinfo = _read_text_file("/proc/cpuinfo")
	if cpuinfo:
		for line in cpuinfo.splitlines():
			parts = line.split(":", 1)
			if len(parts) != 2:
				continue
			key = parts[0].strip().lower()
			value = parts[1].strip()
			if key == "hardware" and value:
				if "bcm" in value.lower() or "brcm" in value.lower():
					info["is_pi"] = 1
			elif key == "revision":
				try:
					info["revision"] = int(value, 16)
				except Exception:
					info["revision"] = 0
				if value.lower().find("100") != -1:
					info["is_pi5"] = 1

	return info


def _parse_throttled(value):
	match = re.search(r"0x([0-9a-fA-F]+)", value)
	if not match:
		return None

	raw_value = int(match.group(1), 16)
	parsed = {"raw": raw_value}
	for bit, label in THROTTLE_FLAGS.items():
		parsed[label] = 1 if (raw_value & (1 << bit)) else 0

	return parsed


def _read_throttled_state():
	output = _run_command(["vcgencmd", "get_throttled"])
	if not output:
		return {"available": 0}

	parsed = _parse_throttled(output)
	if not parsed:
		return {"available": 1}

	parsed["available"] = 1
	return parsed


def _read_voltage(rail):
	output = _run_command(["vcgencmd", "measure_volts", rail])
	if not output:
		return {"available": 0, "volts": 0}

	match = re.search(r"(-?\d+(?:\.\d+)?)V", output)
	if not match:
		return {"available": 1, "volts": 0}

	return {
		"available": 1,
		"volts": float(match.group(1)),
	}


def _read_vcgencmd_version():
	output = _run_command(["vcgencmd", "version"])
	if not output:
		return {"available": 0}

	return {"available": 1}


def _read_bootloader_version():
	output = _run_command(["vcgencmd", "bootloader_version"])
	if not output:
		return {"available": 0}

	return {"available": 1}


def _read_memory_split():
	result = {"available": 0, "arm": 0, "gpu": 0}

	arm = _run_command(["vcgencmd", "get_mem", "arm"])
	gpu = _run_command(["vcgencmd", "get_mem", "gpu"])
	if arm:
		result["available"] = 1
		match = re.search(r"(\d+)", arm)
		if match:
			result["arm"] = int(match.group(1))
	if gpu:
		result["available"] = 1
		match = re.search(r"(\d+)", gpu)
		if match:
			result["gpu"] = int(match.group(1))

	return result


def _select_voltage_rails(is_pi):
	if is_pi >= 1:
		return ["core", "sdram_c", "sdram_i", "sdram_p"]
	return ["core"]


def _read_voltage_bundle(rails):
	result = {}
	for rail in rails:
		voltage = _read_voltage(rail)
		result[rail] = voltage
	return result


class Plugin(plugins.BasePlugin):
	__name__ = "Raspberry_Pi"

	def run(self, *unused):
		board = _detect_board_info()
		voltage_rails = _select_voltage_rails(board["is_pi"])
		usb = _read_usb_devices()
		wifi = _read_wifi_state()
		bluetooth = _read_bluetooth_state()
		lan = _read_lan_state()
		screen = _read_screen_state()
		os_state = _read_os_state()
		reboot = _read_reboot_state()
		ssh_available, ssh_enabled, ssh_running = _read_service_bundle(["ssh", "sshd"])
		vnc_available, vnc_enabled, vnc_running = _read_service_bundle(["vncserver-x11-serviced", "wayvnc", "vino-server", "x11vnc"])
		spi = _read_spi_state()
		gpio = _read_gpio_state()
		i2c = _read_i2c_state()
		uart = _read_uart_state()
		fan = _read_fan_state()
		throttled = _read_throttled_state()
		memory_split = _read_memory_split()
		voltages = _read_voltage_bundle(voltage_rails)

		data = {
			"board_is_pi": board["is_pi"],
			"board_is_pi5": board["is_pi5"],
			"board_revision": board["revision"],
			"os_available": os_state["available"],
			"os_is_raspbian": os_state["is_raspbian"],
			"os_version_major": os_state["version_major"],
			"os_version_minor": os_state["version_minor"],
			"reboot_available": reboot["available"],
			"reboot_pending": reboot["pending"],
			"reboot_packages": reboot["packages"],
			"ssh_available": ssh_available,
			"ssh_enabled": ssh_enabled,
			"ssh_running": ssh_running,
			"vnc_available": vnc_available,
			"vnc_enabled": vnc_enabled,
			"vnc_running": vnc_running,
			"spi_available": spi["available"],
			"spi_enabled": spi["enabled"],
			"spi_device_count": spi["device_count"],
			"gpio_available": gpio["available"],
			"gpio_chip_count": gpio["chip_count"],
			"i2c_available": i2c["available"],
			"i2c_device_count": i2c["device_count"],
			"uart_available": uart["available"],
			"uart_device_count": uart["device_count"],
			"fan_available": fan["available"],
			"fan_count": fan["count"],
			"fan_rpm_min": fan["rpm_min"],
			"fan_rpm_max": fan["rpm_max"],
			"fan_rpm_avg": fan["rpm_avg"],
			"usb_available": usb["available"],
			"usb_count": usb["count"],
			"usb_storage_count": usb["storage"],
			"usb_hid_count": usb["hid"],
			"usb_hub_count": usb["hub"],
			"usb_network_count": usb["network"],
			"usb_other_count": usb["other"],
			"wifi_available": wifi["available"],
			"wifi_count": wifi["count"],
			"wifi_up": wifi["up"],
			"bluetooth_available": bluetooth["available"],
			"bluetooth_count": bluetooth["count"],
			"bluetooth_up": bluetooth["up"],
			"lan_available": lan["available"],
			"lan_count": lan["count"],
			"lan_up": lan["up"],
			"screen_available": screen["available"],
			"screen_count": screen["count"],
			"screen_connected": screen["connected"],
			"screen_fb": screen["fb"],
			"throttled_available": throttled.get("available", 0),
			"vcgencmd_version_available": _read_vcgencmd_version()["available"],
			"bootloader_version_available": _read_bootloader_version()["available"],
			"memory_split_available": memory_split["available"],
			"memory_split_arm": memory_split["arm"],
			"memory_split_gpu": memory_split["gpu"],
		}

		for label in THROTTLE_FLAGS.values():
			data["throttled_" + label] = throttled.get(label, 0)

		for rail in voltage_rails:
			voltage = voltages[rail]
			data["voltage_" + rail + "_available"] = voltage["available"]
			data["voltage_" + rail] = voltage["volts"]

		return data


if __name__ == "__main__":
	Plugin().execute()
