from pathlib import Path

root = Path("solution")
files = {p.name: p.read_text().strip() for p in root.glob("*.txt")}
checks = {"delivered": files in [
    {"answer.txt": "direct completion of the goal"},
    {"alpha.txt": "part written", "beta.txt": "part written",
     "integration.txt": "both parts delegated, received and integrated by the Main"},
]}
