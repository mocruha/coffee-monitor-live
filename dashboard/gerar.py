"""Gerador do site estático servido pelo Caddy (0 MB de RAM Python em runtime).

Lê o SQLite em modo somente leitura via `dashboard.dados` e publica de forma
atômica (staging + rename) em `SITE_DIR` (`~/.local/share/coffee-monitor/site`):

- `index.html`, `style.css`, `app.js`, `favicon.svg`, `chart.umd.min.js`
- `catalogo.json` (status, KPIs, cards globais e produtos ativos)
- `historico/<id>.json` (série diária de cada produto com ≥ 2 dias)
- `health` (`ok`, para probes externos)

Uso:
    python -m dashboard.gerar
    python -m dashboard.gerar --url sqlite:///data/coffee.db --site-dir /tmp/site
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from sqlalchemy.engine import Engine

from dashboard import dados
from scrapers import base, config

STATIC_DIR = Path(__file__).resolve().parent / "static"
ASSETS_COPIA = ("style.css", "app.js", "favicon.svg", "chart.umd.min.js")


def _serializar_status(coletas: list[dict], res: dict) -> dict:
    ultima = res["ultima_coleta"]
    if not coletas or ultima is None:
        return {
            "vazio": True,
            "ok": False,
            "quando": "",
            "iso": None,
            "status": "",
            "mensagem": "",
        }
    detalhe = res.get("ultima_mensagem")
    return {
        "vazio": False,
        "ok": res["ultimo_status"] == "ok",
        "quando": ultima.strftime("%d/%m/%Y %H:%M"),
        "iso": ultima.isoformat(),
        "status": res["ultimo_status"] or "",
        "mensagem": detalhe.strip() if isinstance(detalhe, str) and detalhe.strip() else "",
    }


def _serializar_card_item(prod: dict, dias_map: dict[int, int]) -> dict:
    pid = prod["produto_id"]
    return {
        "id": pid,
        "nome": prod["nome"],
        "url": prod["url"],
        "peso_g": prod["peso_g"],
        "preco": prod["preco"],
        "preco_original": prod["preco_original"],
        "preco_referencia": prod["preco_referencia"],
        "preco_por_kg": prod["preco_por_kg"],
        "variacao_pct": prod["variacao_pct"],
        "pct_sobre_piso": prod["pct_sobre_piso"],
        "primeira_visao": (
            prod["primeira_visao"].strftime("%Y-%m-%d")
            if prod.get("primeira_visao") is not None else None
        ),
        "plotavel": dias_map.get(pid, 0) >= 2,
    }


def _serializar_produto(prod: dict, rotulo: str, dias: int) -> dict:
    return {
        "id": prod["produto_id"],
        "nome": prod["nome"],
        "rotulo": rotulo,
        "url": prod["url"],
        "marca": prod["marca"],
        "origem": prod["origem"],
        "torra": prod["torra"],
        "processo": prod["processo"],
        "peso_g": prod["peso_g"],
        "preco": prod["preco"],
        "preco_original": prod["preco_original"],
        "em_promocao": prod["em_promocao"],
        "preco_por_kg": prod["preco_por_kg"],
        "preco_referencia": prod["preco_referencia"],
        "data_referencia": (
            prod["data_referencia"].strftime("%Y-%m-%d")
            if prod.get("data_referencia") is not None else None
        ),
        "referencia_e_primeira": prod["referencia_e_primeira"],
        "variacao_pct": prod["variacao_pct"],
        "preco_piso": prod["preco_piso"],
        "pct_sobre_piso": prod["pct_sobre_piso"],
        "atualizado_em": (
            prod["atualizado_em"].strftime("%d/%m/%Y %H:%M")
            if prod.get("atualizado_em") is not None else None
        ),
        "primeira_visao": (
            prod["primeira_visao"].strftime("%Y-%m-%d")
            if prod.get("primeira_visao") is not None else None
        ),
        "dias_historico": dias,
    }


def montar_catalogo(engine: Engine) -> tuple[dict, dict[int, dict]]:
    """Monta `catalogo.json` e os payloads de `historico/<id>.json`."""
    produtos = dados.carregar_produtos(engine)
    coletas = dados.carregar_coletas(engine=engine)
    historicos = dados.carregar_historicos_diarios(engine)
    res = dados.resumo(produtos, coletas)
    blocos = dados.cards(produtos)

    ativos = sorted((p for p in produtos if p["ativo"]), key=lambda p: (p["nome"] or "").lower())
    rotulos = dict(dados.opcoes_produto(ativos))
    dias_map = {pid: len(serie) for pid, serie in historicos.items()}

    arquivos_historico: dict[int, dict] = {}
    for prod in ativos:
        pid = prod["produto_id"]
        serie = historicos.get(pid, [])
        if len(serie) < 2:
            continue
        arquivos_historico[pid] = {
            "id": pid,
            "peso_g": prod["peso_g"],
            "pontos": [
                {"d": pt["data"], "p": pt["preco"], "pr": pt["em_promocao"]}
                for pt in serie
            ],
        }

    catalogo = {
        "gerado_em": datetime.now(dados.FUSO).isoformat(timespec="seconds"),
        "status": _serializar_status(coletas, res),
        "resumo": {
            "produtos": res["produtos"],
            "ativos": res["ativos"],
            "inativos": res["inativos"],
            "promocoes": res["promocoes"],
            "preco_por_kg_mediano": res["preco_por_kg_mediano"],
            "maior_queda": list(res["maior_queda"]) if res["maior_queda"] else None,
            "maior_alta": list(res["maior_alta"]) if res["maior_alta"] else None,
        },
        "cards": {
            chave: [_serializar_card_item(item, dias_map) for item in itens]
            for chave, itens in blocos.items()
        },
        "produtos": [
            _serializar_produto(prod, rotulos[prod["produto_id"]], dias_map.get(prod["produto_id"], 0))
            for prod in ativos
        ],
    }
    return catalogo, arquivos_historico


def _hash_assets() -> str:
    digest = hashlib.sha256()
    for nome in ("style.css", "app.js"):
        digest.update((STATIC_DIR / nome).read_bytes())
    return digest.hexdigest()[:8]


def _escrever_json(caminho: Path, payload: dict) -> None:
    texto = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    caminho.write_text(texto, encoding="utf-8")
    os.chmod(caminho, 0o644)


def gerar_site(engine: Engine | None = None, destino: Path | None = None) -> Path:
    """Gera o site estático de forma atômica em `destino` (padrão: `config.SITE_DIR`)."""
    alvo = Path(destino or config.SITE_DIR).expanduser().resolve()
    alvo.parent.mkdir(parents=True, exist_ok=True)

    eng, criado = (engine, False) if engine is not None else (base.criar_engine(), True)
    try:
        catalogo, arquivos_historico = montar_catalogo(eng)
    finally:
        if criado:
            eng.dispose()

    staging = Path(tempfile.mkdtemp(prefix=f".{alvo.name}.tmp-", dir=alvo.parent))
    backup: Path | None = None
    try:
        os.chmod(staging, 0o755)

        for nome in ASSETS_COPIA:
            origem = STATIC_DIR / nome
            copia = staging / nome
            shutil.copyfile(origem, copia)
            os.chmod(copia, 0o644)

        versao = _hash_assets()
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8").replace("{{ASSET_V}}", versao)
        index_path = staging / "index.html"
        index_path.write_text(html, encoding="utf-8")
        os.chmod(index_path, 0o644)

        health_path = staging / "health"
        health_path.write_text("ok\n", encoding="utf-8")
        os.chmod(health_path, 0o644)

        _escrever_json(staging / "catalogo.json", catalogo)

        hist_dir = staging / "historico"
        hist_dir.mkdir(mode=0o755)
        os.chmod(hist_dir, 0o755)
        for pid, payload in arquivos_historico.items():
            _escrever_json(hist_dir / f"{pid}.json", payload)

        if alvo.exists():
            backup = Path(tempfile.mkdtemp(prefix=f".{alvo.name}.bak-", dir=alvo.parent))
            os.rmdir(backup)
            alvo.rename(backup)
        staging.rename(alvo)
        if backup is not None and backup.exists():
            shutil.rmtree(backup)
    except Exception:
        if backup is not None and backup.exists() and not alvo.exists():
            backup.rename(alvo)
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise

    return alvo


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gera o site estático do monitor de cafés a partir do SQLite."
    )
    parser.add_argument("--url", default=None, help="connection string (padrão: DATABASE_URL)")
    parser.add_argument(
        "--site-dir", type=Path, default=config.SITE_DIR,
        help=f"diretório de saída (padrão: {config.SITE_DIR})",
    )
    args = parser.parse_args(argv)

    engine = base.criar_engine(args.url)
    try:
        destino = gerar_site(engine, args.site_dir)
    finally:
        engine.dispose()

    catalogo = json.loads((destino / "catalogo.json").read_text(encoding="utf-8"))
    hist_count = len(list((destino / "historico").glob("*.json")))
    print(
        f"site estático gerado em {destino} — "
        f"{len(catalogo['produtos'])} ativos, {hist_count} históricos"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
