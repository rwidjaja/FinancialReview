"""Export every Plotly figure in an EXECUTED notebook to PNG (needs kaleido). Local QA helper, not used by the notebook.

    python export_figures.py executed.ipynb out_dir [width]
Files are named NN_<layout.meta>.png where meta is the name given to style.show(fig, name).
"""
import sys
from pathlib import Path
import nbformat
import plotly.io as pio

nb = nbformat.read(sys.argv[1], as_version=4)
out = Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
width = int(sys.argv[3]) if len(sys.argv) > 3 else 1200
n = 0
for cell in nb.cells:
    for o in cell.get("outputs", []):
        data = o.get("data", {}) if o.output_type in ("display_data", "execute_result") else {}
        spec = data.get("application/vnd.plotly.v1+json")
        if spec:
            import json
            fig = pio.from_json(json.dumps(spec))
            n += 1
            name = fig.layout.meta if isinstance(fig.layout.meta, str) else "figure"
            fig.write_image(out / f"{n:02d}_{name}.png", width=width, scale=1)
print("exported", n)
