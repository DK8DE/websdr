import json
from pathlib import Path
c=json.loads(Path("/home/dk8de/websdr/config.json").read_text())
for k in ("local_audio","touchdisplay"):
    print("===", k, "===")
    print(json.dumps(c.get(k), indent=2, ensure_ascii=False))
st=Path("/home/dk8de/websdr/local_audio_state.json")
print("=== local_audio_state.json exists", st.is_file(), "===")
if st.is_file():
    print(st.read_text())
