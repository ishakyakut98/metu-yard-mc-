"""`python -m odtu_asistan` = `odtu` (Windows görevleri pencere açmamak için pythonw ile çağırır)."""

from odtu_asistan.interfaces.cli import app

if __name__ == "__main__":
    app(prog_name="odtu")
