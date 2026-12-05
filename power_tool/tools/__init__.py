from power_tool.tools import (console, disk_cleanup, installed_apps,
                              ip_scanner, license_info, log_collector,
                              network, processes, restore_point, services,
                              space_analyzer, speedup, system_info,
                              usb_guard, users_groups)

REGISTRY: list = [
    ("Core", [
        ("USB Guard", usb_guard),
        ("Windows Speedup", speedup),
        ("Log Collector", log_collector),
        ("System Info", system_info),
    ]),
    ("Admin", [
        ("Network", network),
        ("IP Scanner", ip_scanner),
        ("Console", console),
        ("Installed Apps", installed_apps),
        ("Users & Groups", users_groups),
        ("Processes", processes),
        ("Services", services),
    ]),
    ("System", [
        ("Disk & Cleanup", disk_cleanup),
        ("Space Analyzer", space_analyzer),
        ("Restore Point", restore_point),
        ("License Info", license_info),
    ]),
]
