"""Claude Desktop eklentisinin (.mcpb, server.type = "uv") giriş noktası: `odtu mcp` ile aynı.

Claude Desktop paketi açar, `pyproject.toml`'daki bağımlılıkları uv ile kurar ve bu dosyayı
çalıştırır. Giriş bilgileri burada sorulmaz; kurulum terminalde `uvx odtu-asistan init` ile yapılır.
"""

from odtu_asistan.interfaces.cli import app

if __name__ == "__main__":
    app(["mcp"], prog_name="odtu")
