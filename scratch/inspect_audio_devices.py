import sounddevice as sd
import json

print("Default devices:", sd.default.device)
print("Default hostapi:", sd.default.hostapi)
apis = sd.query_hostapis()
for idx, a in enumerate(apis):
    print(f"HostAPI {idx}: {a['name']}, default_in={a['default_input_device']}, default_out={a['default_output_device']}")

devs = sd.query_devices()
print("\n--- OUTPUT DEVICES ---")
for idx, d in enumerate(devs):
    if d['max_output_channels'] > 0:
        api_name = apis[d['hostapi']]['name']
        print(f"Dev {idx}: {d['name']} | API: {api_name} | low_lat: {d.get('default_low_output_latency')} | high_lat: {d.get('default_high_output_latency')}")

print("\n--- INPUT DEVICES ---")
for idx, d in enumerate(devs):
    if d['max_input_channels'] > 0:
        api_name = apis[d['hostapi']]['name']
        print(f"Dev {idx}: {d['name']} | API: {api_name} | low_lat: {d.get('default_low_input_latency')} | high_lat: {d.get('default_high_input_latency')}")
