"""
=======================================================
  SERVIDOR WEB - Agendador da Automação SSW
  Acesse: http://localhost:5000
=======================================================
"""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone, timedelta
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    TZ_BR = ZoneInfo("America/Sao_Paulo")
except ImportError:
    TZ_BR = timezone(timedelta(hours=-3))


def get_agora():
    return datetime.now(TZ_BR)


from flask import Flask, jsonify, request, send_file
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

import automacao_ssw
import automacao_036
import login_ssw
import upload_filebrowser

GLOBAL_LOCK = threading.Lock()

# Controle de parada imediata (instant stop) por automação
ACTIVE_EXEC = {
    "081": {"loop": None, "task": None, "stop_event": threading.Event()},
    "036": {"loop": None, "task": None, "stop_event": threading.Event()},
}

# ─────────────────────────────────────────────────────
#  ESTADO GLOBAL — 081
# ─────────────────────────────────────────────────────
BASE_DIR    = Path(__file__).parent
CONFIG_FILE = BASE_DIR / "config_agendamentos.json"

app       = Flask(__name__)
scheduler = BackgroundScheduler(timezone="America/Sao_Paulo")

LOG_BUFFER  = deque(maxlen=500)
STATUS      = {"rodando": False, "parando": False, "cancelado": False, "ultimo": None, "proximo": None}


def adicionar_log(linha: str):
    LOG_BUFFER.append(linha)


automacao_ssw.set_log_callback(adicionar_log)

# ─────────────────────────────────────────────────────
#  ESTADO GLOBAL — 036
# ─────────────────────────────────────────────────────
CONFIG_FILE_036 = BASE_DIR / "config_agendamentos_036.json"

LOG_BUFFER_036  = deque(maxlen=500)
STATUS_036      = {"rodando": False, "parando": False, "cancelado": False, "ultimo": None, "proximo": None}


def adicionar_log_036(linha: str):
    LOG_BUFFER_036.append(linha)


automacao_036.set_log_callback(adicionar_log_036)


# ─────────────────────────────────────────────────────
#  PARADA IMEDIATA (INSTANT STOP)
# ─────────────────────────────────────────────────────
def solicitar_parada(chave: str) -> tuple[bool, str]:
    """
    Cancela imediatamente a automação em execução ('081' ou '036'),
    interrompendo o Playwright na mesma hora via asyncio.Task.cancel().
    """
    status_dict = STATUS if chave == "081" else STATUS_036
    log_fn = adicionar_log if chave == "081" else adicionar_log_036
    exec_info = ACTIVE_EXEC[chave]

    if not status_dict["rodando"]:
        return False, f"Automação {chave} não está em execução."

    status_dict["parando"] = True
    exec_info["stop_event"].set()
    log_fn(f"[STOP] ⛔ Parada imediata solicitada para automação {chave}...")

    loop = exec_info.get("loop")
    task = exec_info.get("task")
    if loop is not None and task is not None and not loop.is_closed():
        try:
            loop.call_soon_threadsafe(task.cancel)
        except Exception as e:
            log_fn(f"[STOP] ⚠ Aviso ao cancelar task: {e}")

    # Se havia navegador manual aberto aguardando, encerra também
    try:
        if _vnc_login_proc and _vnc_login_proc.poll() is None:
            _vnc_login_proc.terminate()
    except Exception:
        pass

    return True, f"Parada imediata enviada para automação {chave}!"


# ─────────────────────────────────────────────────────
#  AGENDAMENTOS — 081
# ─────────────────────────────────────────────────────
def salvar_config(agendamentos: list):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(agendamentos, f, ensure_ascii=False, indent=2)


def carregar_config() -> list:
    if CONFIG_FILE.exists():
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def reconstruir_scheduler(agendamentos: list):
    """Remove todos os jobs da 081 e recria com a lista atual."""
    for job in scheduler.get_jobs():
        if job.id.startswith("job_"):
            job.remove()

    for ag in agendamentos:
        hora, minuto = ag["hora"].split(":")
        scheduler.add_job(
            rodar_automacao_job,
            CronTrigger(hour=int(hora), minute=int(minuto)),
            id=f"job_{ag['hora'].replace(':','_')}",
            name=f"Automação SSW {ag['hora']}",
            replace_existing=True,
        )

    atualizar_proximo()


def atualizar_proximo():
    jobs = [j for j in scheduler.get_jobs() if j.id.startswith("job_")]
    if jobs:
        proximos = [getattr(j, "next_run_time", None) for j in jobs]
        proximos = [p for p in proximos if p is not None]
        if proximos:
            prox = min(proximos)
            STATUS["proximo"] = prox.strftime("%d/%m/%Y %H:%M")
            return
    STATUS["proximo"] = None


# ─────────────────────────────────────────────────────
#  EXECUTAR AUTOMAÇÃO — 081
# ─────────────────────────────────────────────────────
def rodar_automacao_job():
    if STATUS["rodando"]:
        adicionar_log("[AVISO] Automação 081 já está rodando, pulando esta execução.")
        return

    stop_event = ACTIVE_EXEC["081"]["stop_event"]
    stop_event.clear()
    STATUS["rodando"] = True
    STATUS["parando"] = False
    STATUS["cancelado"] = False

    adicionar_log("[FILA] Aguardando liberação do sistema para iniciar 081...")
    lock_adquirido = False
    try:
        while not stop_event.is_set():
            if GLOBAL_LOCK.acquire(timeout=0.25):
                lock_adquirido = True
                break

        if stop_event.is_set():
            STATUS["cancelado"] = True
            adicionar_log("[STOP] ⛔ Execução 081 cancelada na fila antes de iniciar.")
            return

        STATUS["ultimo"] = get_agora().strftime("%d/%m/%Y %H:%M:%S")
        adicionar_log(f"[AGENDAMENTO] Iniciando automação 081 — {STATUS['ultimo']}")

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        task = loop.create_task(automacao_ssw.executar_automacao())
        ACTIVE_EXEC["081"]["loop"] = loop
        ACTIVE_EXEC["081"]["task"] = task

        sucesso = False
        cancelado = False
        try:
            if stop_event.is_set():
                task.cancel()
            sucesso = loop.run_until_complete(task)
        except asyncio.CancelledError:
            cancelado = True
            STATUS["cancelado"] = True
            adicionar_log("[STOP] ⛔ Automação 081 interrompida imediatamente.")
        finally:
            ACTIVE_EXEC["081"]["loop"] = None
            ACTIVE_EXEC["081"]["task"] = None
            try:
                loop.close()
            except Exception:
                pass

        if cancelado:
            return

        if sucesso:
            adicionar_log("[SUCESSO] Automação concluída ✔")
            if not stop_event.is_set():
                try:
                    upload_filebrowser.upload_para_filebrowser(
                        ["RJO.xlsx", "FSP.xlsx", "BAR.xlsx", "ARA.xlsx", "TRA.xlsx"],
                        log_fn=adicionar_log
                    )
                except Exception as e_up:
                    adicionar_log(f"[FILEBROWSER] ⚠ Erro no upload: {e_up}")
        else:
            adicionar_log("[ERRO] Automação terminou com erro ✘")
    except Exception as e:
        adicionar_log(f"[ERRO CRÍTICO] {e}")
    finally:
        if lock_adquirido:
            GLOBAL_LOCK.release()
        STATUS["rodando"] = False
        STATUS["parando"] = False
        stop_event.clear()
        atualizar_proximo()


# ─────────────────────────────────────────────────────
#  ROTAS DA API — 081
# ─────────────────────────────────────────────────────
@app.route("/api/status")
def api_status():
    atualizar_proximo()
    filiais = ["RJO", "FSP", "TRA", "BAR", "ARA"]
    prontas = sum(1 for f in filiais if (BASE_DIR / f"{f}.xlsx").exists())
    rjo = BASE_DIR / "RJO.xlsx"
    return jsonify({
        "rodando": STATUS["rodando"],
        "parando": STATUS["parando"],
        "cancelado": STATUS["cancelado"],
        "ultimo":  STATUS["ultimo"],
        "proximo": STATUS["proximo"],
        "filiais_prontas": prontas,
        "filiais_total": len(filiais),
        "rjo_existe": rjo.exists(),
        "rjo_modificado": datetime.fromtimestamp(rjo.stat().st_mtime, TZ_BR).strftime("%d/%m/%Y %H:%M:%S")
                          if rjo.exists() else None,
    })


@app.route("/api/logs")
def api_logs():
    ultimo_idx = int(request.args.get("desde", 0))
    todas = list(LOG_BUFFER)
    novas = todas[ultimo_idx:]
    return jsonify({"logs": novas, "total": len(todas)})


@app.route("/api/agendamentos", methods=["GET"])
def api_lista_agendamentos():
    return jsonify(carregar_config())


@app.route("/api/agendamentos", methods=["POST"])
def api_salvar_agendamentos():
    data = request.get_json() or {}
    agendamentos = sorted(data.get("agendamentos", []), key=lambda x: x["hora"])
    salvar_config(agendamentos)
    reconstruir_scheduler(agendamentos)
    return jsonify({"ok": True, "quantidade": len(agendamentos)})


@app.route("/api/executar", methods=["POST"])
def api_executar_agora():
    if STATUS["rodando"]:
        return jsonify({"ok": False, "msg": "Automação 081 já está rodando!"})
    t = threading.Thread(target=rodar_automacao_job, daemon=True)
    t.start()
    return jsonify({"ok": True, "msg": "Automação 081 iniciada!"})


@app.route("/api/parar", methods=["POST"])
def api_parar_081():
    ok, msg = solicitar_parada("081")
    return jsonify({"ok": ok, "msg": msg})


@app.route("/api/parar_tudo", methods=["POST"])
def api_parar_tudo():
    paradas = []
    if STATUS["rodando"]:
        ok, _ = solicitar_parada("081")
        if ok:
            paradas.append("081")
    if STATUS_036["rodando"]:
        ok, _ = solicitar_parada("036")
        if ok:
            paradas.append("036")
    if not paradas:
        return jsonify({"ok": False, "msg": "Nenhuma automação em execução no momento."})
    return jsonify({"ok": True, "msg": f"Parada imediata enviada para: {', '.join(paradas)}."})


@app.route("/api/abrir_rjo", methods=["POST"])
def api_abrir_rjo():
    rjo = BASE_DIR / "RJO.xlsx"
    if rjo.exists():
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(rjo))
            else:
                adicionar_log("[AVISO] Abertura direta de arquivo não suportada neste ambiente (Linux/Docker).")
        except Exception as e:
            adicionar_log(f"[ERRO] Falha ao abrir arquivo: {e}")
        return jsonify({"ok": True})
    return jsonify({"ok": False, "msg": "RJO.xlsx não encontrado"})


@app.route("/download/<filial>.xlsx", methods=["GET"])
def download_filial(filial):
    """Rota dinâmica para baixar a planilha da filial especificada."""
    filial = filial.upper()
    arquivo = BASE_DIR / f"{filial}.xlsx"
    if arquivo.exists():
        return send_file(
            arquivo,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True
        )
    return f"Planilha {filial}.xlsx ainda não foi gerada", 404


@app.route("/api/planilhas", methods=["GET"])
def api_planilhas():
    filiais_ordem = ["RJO", "FSP", "TRA", "BAR", "ARA"]
    planilhas = []
    for filial in filiais_ordem:
        file = BASE_DIR / f"{filial}.xlsx"
        if file.exists():
            planilhas.append({
                "filial": filial,
                "nome": file.name,
                "existe": True,
                "tamanho": file.stat().st_size,
                "modificado": datetime.fromtimestamp(file.stat().st_mtime, TZ_BR).strftime("%d/%m/%Y %H:%M")
            })
        else:
            planilhas.append({
                "filial": filial,
                "nome": f"{filial}.xlsx",
                "existe": False,
                "tamanho": 0,
                "modificado": None
            })
    return jsonify(planilhas)


# ═══════════════════════════════════════════════════════
#  ROTAS DA API — 036 (completamente separadas)
# ═══════════════════════════════════════════════════════
def salvar_config_036(agendamentos: list):
    with open(CONFIG_FILE_036, "w", encoding="utf-8") as f:
        json.dump(agendamentos, f, ensure_ascii=False, indent=2)


def carregar_config_036() -> list:
    if CONFIG_FILE_036.exists():
        with open(CONFIG_FILE_036, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def reconstruir_scheduler_036(agendamentos: list):
    for job in scheduler.get_jobs():
        if job.id.startswith("job036_"):
            job.remove()
    for ag in agendamentos:
        hora, minuto = ag["hora"].split(":")
        scheduler.add_job(
            rodar_automacao_036_job,
            CronTrigger(hour=int(hora), minute=int(minuto)),
            id=f"job036_{ag['hora'].replace(':','_')}",
            name=f"Automação 036 {ag['hora']}",
            replace_existing=True,
        )
    atualizar_proximo_036()


def atualizar_proximo_036():
    jobs = [j for j in scheduler.get_jobs() if j.id.startswith("job036_")]
    if jobs:
        proximos = [getattr(j, "next_run_time", None) for j in jobs]
        proximos = [p for p in proximos if p is not None]
        if proximos:
            STATUS_036["proximo"] = min(proximos).strftime("%d/%m/%Y %H:%M")
            return
    STATUS_036["proximo"] = None


def rodar_automacao_036_job():
    if STATUS_036["rodando"]:
        adicionar_log_036("[AVISO] Automação 036 já está rodando, pulando.")
        return

    stop_event = ACTIVE_EXEC["036"]["stop_event"]
    stop_event.clear()
    STATUS_036["rodando"] = True
    STATUS_036["parando"] = False
    STATUS_036["cancelado"] = False

    adicionar_log_036("[FILA] Aguardando liberação do sistema para iniciar 036...")
    lock_adquirido = False
    try:
        while not stop_event.is_set():
            if GLOBAL_LOCK.acquire(timeout=0.25):
                lock_adquirido = True
                break

        if stop_event.is_set():
            STATUS_036["cancelado"] = True
            adicionar_log_036("[STOP] ⛔ Execução 036 cancelada na fila antes de iniciar.")
            return

        STATUS_036["ultimo"] = get_agora().strftime("%d/%m/%Y %H:%M:%S")
        adicionar_log_036(f"[AGENDAMENTO] Iniciando automação 036 — {STATUS_036['ultimo']}")

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        task = loop.create_task(automacao_036.executar_automacao())
        ACTIVE_EXEC["036"]["loop"] = loop
        ACTIVE_EXEC["036"]["task"] = task

        sucesso = False
        cancelado = False
        try:
            if stop_event.is_set():
                task.cancel()
            sucesso = loop.run_until_complete(task)
        except asyncio.CancelledError:
            cancelado = True
            STATUS_036["cancelado"] = True
            adicionar_log_036("[STOP] ⛔ Automação 036 interrompida imediatamente.")
        finally:
            ACTIVE_EXEC["036"]["loop"] = None
            ACTIVE_EXEC["036"]["task"] = None
            try:
                loop.close()
            except Exception:
                pass

        if cancelado:
            return

        if sucesso:
            adicionar_log_036("[SUCESSO] Automação 036 concluída ✔")
            if not stop_event.is_set():
                try:
                    upload_filebrowser.upload_para_filebrowser(
                        ["relatorio_036.xlsx"],
                        log_fn=adicionar_log_036
                    )
                except Exception as e_up:
                    adicionar_log_036(f"[FILEBROWSER] ⚠ Erro no upload: {e_up}")
        else:
            adicionar_log_036("[ERRO] Automação 036 terminou com erro ✘")
    except Exception as e:
        adicionar_log_036(f"[ERRO CRÍTICO] {e}")
    finally:
        if lock_adquirido:
            GLOBAL_LOCK.release()
        STATUS_036["rodando"] = False
        STATUS_036["parando"] = False
        stop_event.clear()
        atualizar_proximo_036()


@app.route("/036/api/status")
def api_status_036():
    atualizar_proximo_036()
    arq = BASE_DIR / automacao_036.CONFIG["arquivo_final"]
    return jsonify({
        "rodando": STATUS_036["rodando"],
        "parando": STATUS_036["parando"],
        "cancelado": STATUS_036["cancelado"],
        "ultimo":  STATUS_036["ultimo"],
        "proximo": STATUS_036["proximo"],
        "arquivo_existe": arq.exists(),
        "arquivo_tamanho": arq.stat().st_size if arq.exists() else 0,
        "arquivo_modificado": datetime.fromtimestamp(arq.stat().st_mtime, TZ_BR).strftime("%d/%m/%Y %H:%M:%S")
                              if arq.exists() else None,
    })


@app.route("/036/api/logs")
def api_logs_036():
    ultimo_idx = int(request.args.get("desde", 0))
    todas = list(LOG_BUFFER_036)
    novas = todas[ultimo_idx:]
    return jsonify({"logs": novas, "total": len(todas)})


@app.route("/036/api/agendamentos", methods=["GET"])
def api_lista_agendamentos_036():
    return jsonify(carregar_config_036())


@app.route("/036/api/agendamentos", methods=["POST"])
def api_salvar_agendamentos_036():
    data = request.get_json() or {}
    agendamentos = sorted(data.get("agendamentos", []), key=lambda x: x["hora"])
    salvar_config_036(agendamentos)
    reconstruir_scheduler_036(agendamentos)
    return jsonify({"ok": True, "quantidade": len(agendamentos)})


@app.route("/036/api/executar", methods=["POST"])
def api_executar_036():
    if STATUS_036["rodando"]:
        return jsonify({"ok": False, "msg": "Automação 036 já está rodando!"})
    t = threading.Thread(target=rodar_automacao_036_job, daemon=True)
    t.start()
    return jsonify({"ok": True, "msg": "Automação 036 iniciada!"})


@app.route("/036/api/parar", methods=["POST"])
def api_parar_036():
    ok, msg = solicitar_parada("036")
    return jsonify({"ok": ok, "msg": msg})


@app.route("/036/download/<filename>", methods=["GET"])
def download_036(filename):
    arquivo = BASE_DIR / filename
    if arquivo.exists():
        return send_file(
            arquivo,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True
        )
    return f"Arquivo {filename} ainda não foi gerado", 404


# ─────────────────────────────────────────────────────
#  FRONTEND ROUTES & FILEBROWSER API
# ─────────────────────────────────────────────────────
@app.route("/081")
def index_081():
    with open(BASE_DIR / "index.html", encoding="utf-8") as f:
        return f.read()


@app.route("/036")
def index_036():
    with open(BASE_DIR / "index_036.html", encoding="utf-8") as f:
        return f.read()


@app.route("/admin")
def index_admin():
    with open(BASE_DIR / "index_admin.html", encoding="utf-8") as f:
        return f.read()


@app.route("/api/filebrowser/config", methods=["GET", "POST"])
def api_filebrowser_config():
    if request.method == "POST":
        cfg = request.get_json() or {}
        upload_filebrowser.salvar_config(cfg)
        return jsonify({"ok": True})
    return jsonify(upload_filebrowser.carregar_config())


@app.route("/api/filebrowser/testar", methods=["POST"])
def api_filebrowser_testar():
    logs = []
    def coletar_log(msg):
        logs.append(msg)
    ok = upload_filebrowser.upload_para_filebrowser(log_fn=coletar_log)
    return jsonify({"ok": ok, "logs": logs})


# ─────────────────────────────────────────────────────
#  KEEP-ALIVE E STATUS SSW (Sessão + Auto-Relogin)
# ─────────────────────────────────────────────────────
_ultimo_relogin_auto_falho = None
_ssw_status_cache = {"ts": 0.0, "data": None}


def _resposta_menu_valida(r) -> bool:
    """Confirma se a resposta HTTP de /bin/menu01 indica sessão realmente ativa."""
    if r.status_code != 200:
        return False
    if "ssw0422" in str(r.url):
        return False
    txt = r.text or ""
    if "Página não encontrada" in txt:
        return False
    return ('id="2"' in txt) or ('name="f2"' in txt) or ("menu01" in txt.lower())


def _consultar_status_ssw(usar_cache: bool = False) -> dict:
    agora_ts = time.time()
    if usar_cache and _ssw_status_cache["data"] and (agora_ts - _ssw_status_cache["ts"] < 30):
        return _ssw_status_cache["data"]

    storage_file = BASE_DIR / "storage_state.json"
    if not storage_file.exists():
        res = {
            "ativo": False,
            "login_em": None,
            "mensagem": "Nenhuma sessão salva no servidor. Clique em 'Renovar Login Automático' ou 'Login Manual'."
        }
        _ssw_status_cache.update({"ts": agora_ts, "data": res})
        return res

    try:
        with open(storage_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        cookies = {c["name"]: c["value"] for c in data.get("cookies", []) if "ssw" in c.get("domain", "")}
        if not cookies:
            res = {
                "ativo": False,
                "login_em": None,
                "mensagem": "Arquivo storage_state.json não possui cookies válidos."
            }
            _ssw_status_cache.update({"ts": agora_ts, "data": res})
            return res

        import httpx
        r = httpx.get(
            "https://tms.ssw.inf.br/bin/menu01",
            cookies=cookies,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"},
            timeout=10.0,
            follow_redirects=True
        )
        mtime = datetime.fromtimestamp(os.path.getmtime(storage_file), TZ_BR)
        hora_str = mtime.strftime("%d/%m às %H:%M")

        if _resposta_menu_valida(r):
            res = {
                "ativo": True,
                "login_em": hora_str,
                "mensagem": f"Sessão ativa e válida (registrada em {hora_str}). Renovação automática habilitada."
            }
        else:
            res = {
                "ativo": False,
                "login_em": hora_str,
                "mensagem": f"Sessão expirou no SSW (HTTP {r.status_code}, último login em {hora_str}). Clique em 'Renovar Login Automático' ou 'Login Manual'."
            }
        _ssw_status_cache.update({"ts": agora_ts, "data": res})
        return res
    except Exception as e:
        return {"ativo": False, "login_em": None, "mensagem": f"Erro ao testar sessão: {e}"}


def keepalive_ssw_job():
    """
    Mantém a sessão do SSW ativa no Proxmox enviando um ping a cada 8 minutos.
    Se a sessão expirar (ex.: após 24h, retornando HTTP 404), tenta renovar o
    login automaticamente usando os cookies de dispositivo confiável (SMS/remember).
    """
    global _ultimo_relogin_auto_falho
    storage_file = BASE_DIR / "storage_state.json"
    if not storage_file.exists():
        return
    try:
        res = _consultar_status_ssw(usar_cache=False)
        if res.get("ativo"):
            _ultimo_relogin_auto_falho = None
            return

        agora = get_agora()
        if _ultimo_relogin_auto_falho and (agora - _ultimo_relogin_auto_falho).total_seconds() < 3600:
            return

        if not GLOBAL_LOCK.acquire(blocking=False):
            return
        try:
            adicionar_log("[KEEP-ALIVE] Sessão expirou. Tentando login automático...")
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            ok, motivo = loop.run_until_complete(
                login_ssw.renovar_sessao_automaticamente(automacao_ssw.CONFIG, log_fn=adicionar_log)
            )
            loop.close()
            _ssw_status_cache["ts"] = 0.0
            if ok:
                _ultimo_relogin_auto_falho = None
                adicionar_log("[KEEP-ALIVE] ✔ Sessão renovada automaticamente com sucesso!")
            else:
                _ultimo_relogin_auto_falho = agora
                adicionar_log(f"[KEEP-ALIVE] ⚠ Renovação automática falhou ({motivo}). Auxílio manual será necessário.")
        finally:
            GLOBAL_LOCK.release()
    except Exception:
        pass


@app.route("/api/ssw/status", methods=["GET"])
def api_ssw_status():
    return jsonify(_consultar_status_ssw(usar_cache=False))


@app.route("/api/resumo_global", methods=["GET"])
def api_resumo_global():
    ssw = _consultar_status_ssw(usar_cache=True)
    return jsonify({
        "rodando_081": STATUS["rodando"],
        "parando_081": STATUS["parando"],
        "rodando_036": STATUS_036["rodando"],
        "parando_036": STATUS_036["parando"],
        "ssw_ativo": ssw.get("ativo", False),
        "ssw_login_em": ssw.get("login_em"),
    })


@app.route("/api/ssw/relogar_auto", methods=["POST"])
def api_ssw_relogar_auto():
    global _ultimo_relogin_auto_falho
    logs = []
    def coletar(m):
        logs.append(m)
        adicionar_log(f"[AUTO-LOGIN] {m}")

    if not GLOBAL_LOCK.acquire(blocking=False):
        return jsonify({"ok": False, "motivo": "Outra automação já está em execução no momento.", "logs": logs}), 409

    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        ok, motivo = loop.run_until_complete(
            login_ssw.renovar_sessao_automaticamente(automacao_ssw.CONFIG, log_fn=coletar)
        )
        loop.close()
        _ssw_status_cache["ts"] = 0.0
        if ok:
            _ultimo_relogin_auto_falho = None
        else:
            _ultimo_relogin_auto_falho = get_agora()
        return jsonify({"ok": ok, "motivo": motivo, "logs": logs})
    except Exception as e:
        return jsonify({"ok": False, "motivo": str(e), "logs": logs}), 500
    finally:
        GLOBAL_LOCK.release()


_vnc_login_proc = None


@app.route("/api/ssw/abrir_navegador", methods=["POST"])
def api_ssw_abrir_navegador():
    global _vnc_login_proc
    try:
        if _vnc_login_proc is None or _vnc_login_proc.poll() is not None:
            python_bin = "/opt/automacao/venv/bin/python" if os.path.exists("/opt/automacao/venv/bin/python") else sys.executable
            script_path = str(BASE_DIR / "ssw_vnc_login.py")
            _vnc_login_proc = subprocess.Popen([python_bin, "-u", script_path])
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/ssw/fechar_navegador", methods=["POST"])
def api_ssw_fechar_navegador():
    global _vnc_login_proc
    try:
        if _vnc_login_proc and _vnc_login_proc.poll() is None:
            _vnc_login_proc.terminate()
            _vnc_login_proc = None
        try:
            subprocess.run(["pkill", "-f", "ssw_vnc_login.py"], capture_output=True)
        except Exception:
            pass
        _ssw_status_cache["ts"] = 0.0
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


@app.route("/")
def index():
    return '''<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>SSW Automation — Console Operacional</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet">
  <style>
    :root {
      --bg: #090d14;
      --surface: #0f1520;
      --surface-2: #161f2e;
      --border: rgba(148, 163, 184, 0.14);
      --border-strong: rgba(148, 163, 184, 0.24);
      --blue: #3b82f6;
      --violet: #8b5cf6;
      --green: #10b981;
      --red: #ef4444;
      --amber: #f59e0b;
      --text: #f1f5f9;
      --text-2: #94a3b8;
      --text-3: #64748b;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    html, body {
      height: 100%;
      font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
      background: var(--bg);
      color: var(--text);
      overflow: hidden;
      -webkit-font-smoothing: antialiased;
    }
    .shell {
      display: flex;
      flex-direction: column;
      height: 100vh;
    }
    .topbar {
      height: 60px;
      background: rgba(15, 21, 32, 0.92);
      border-bottom: 1px solid var(--border);
      padding: 0 24px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      flex-shrink: 0;
      backdrop-filter: blur(12px);
      z-index: 100;
    }
    .topbar-left {
      display: flex;
      align-items: center;
      gap: 24px;
      min-width: 0;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 10px;
      text-decoration: none;
      color: var(--text);
      flex-shrink: 0;
    }
    .brand-mark {
      width: 34px;
      height: 34px;
      border-radius: 9px;
      background: linear-gradient(135deg, var(--blue), var(--violet));
      display: flex;
      align-items: center;
      justify-content: center;
      box-shadow: 0 4px 14px rgba(59, 130, 246, 0.28);
    }
    .brand-mark svg { width: 18px; height: 18px; color: #fff; }
    .brand-text {
      display: flex;
      flex-direction: column;
      line-height: 1.15;
    }
    .brand-name {
      font-size: 0.95rem;
      font-weight: 700;
      letter-spacing: -0.02em;
    }
    .brand-sub {
      font-size: 0.68rem;
      color: var(--text-3);
      font-weight: 500;
      letter-spacing: 0.04em;
      text-transform: uppercase;
    }
    .nav-pills {
      display: flex;
      align-items: center;
      gap: 4px;
      background: var(--bg);
      padding: 4px;
      border-radius: 10px;
      border: 1px solid var(--border);
    }
    .nav-btn {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 7px 14px;
      border-radius: 7px;
      border: 1px solid transparent;
      background: transparent;
      color: var(--text-2);
      font-family: inherit;
      font-size: 0.83rem;
      font-weight: 600;
      cursor: pointer;
      transition: all 0.16s ease;
      white-space: nowrap;
    }
    .nav-btn svg { width: 15px; height: 15px; opacity: 0.75; }
    .nav-btn:hover { color: var(--text); background: rgba(255, 255, 255, 0.04); }
    .nav-btn.active-blue {
      background: rgba(59, 130, 246, 0.14);
      border-color: rgba(59, 130, 246, 0.35);
      color: #60a5fa;
    }
    .nav-btn.active-blue svg { opacity: 1; color: #60a5fa; }
    .nav-btn.active-violet {
      background: rgba(139, 92, 246, 0.15);
      border-color: rgba(139, 92, 246, 0.38);
      color: #a78bfa;
    }
    .nav-btn.active-violet svg { opacity: 1; color: #a78bfa; }
    .nav-btn.active-green {
      background: rgba(16, 185, 129, 0.14);
      border-color: rgba(16, 185, 129, 0.35);
      color: #34d399;
    }
    .nav-btn.active-green svg { opacity: 1; color: #34d399; }

    .run-badge {
      display: none;
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--amber);
      box-shadow: 0 0 8px rgba(245, 158, 11, 0.7);
      animation: blink 1s infinite;
    }
    .run-badge.show { display: inline-block; }

    .topbar-right {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-shrink: 0;
    }
    .session-pill {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 6px 12px;
      border-radius: 999px;
      background: var(--surface-2);
      border: 1px solid var(--border);
      font-size: 0.76rem;
      font-weight: 600;
      color: var(--text-2);
      cursor: pointer;
      transition: all 0.16s;
    }
    .session-pill:hover { border-color: var(--border-strong); color: var(--text); }
    .status-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--text-3);
      flex-shrink: 0;
    }
    .status-dot.ok { background: var(--green); box-shadow: 0 0 8px rgba(16, 185, 129, 0.6); }
    .status-dot.err { background: var(--red); box-shadow: 0 0 8px rgba(239, 68, 68, 0.6); }

    .btn-stop-global {
      display: none;
      align-items: center;
      gap: 6px;
      padding: 7px 14px;
      border-radius: 8px;
      border: 1px solid rgba(239, 68, 68, 0.5);
      background: rgba(239, 68, 68, 0.16);
      color: #fca5a5;
      font-family: inherit;
      font-size: 0.8rem;
      font-weight: 700;
      cursor: pointer;
      transition: all 0.15s;
    }
    .btn-stop-global.show { display: inline-flex; }
    .btn-stop-global:hover { background: var(--red); color: #fff; border-color: var(--red); }
    .btn-stop-global:disabled { opacity: 0.6; cursor: wait; }

    @keyframes blink { 0%, 100% { opacity: 1; } 50% { opacity: 0.35; } }

    .frame-wrap {
      flex: 1;
      width: 100%;
      position: relative;
      background: var(--bg);
    }
    iframe {
      width: 100%;
      height: 100%;
      border: none;
      display: block;
    }
    @media (max-width: 820px) {
      .topbar { padding: 0 12px; gap: 8px; }
      .brand-sub { display: none; }
      .nav-btn span.lbl { display: none; }
      .session-pill span.txt { display: none; }
    }
  </style>
</head>
<body>
  <div class="shell">
    <header class="topbar">
      <div class="topbar-left">
        <div class="brand">
          <div class="brand-mark">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="1" y="3" width="15" height="13" rx="2"/><polygon points="16 8 20 8 23 11 23 16 16 16 16 8"/><circle cx="5.5" cy="18.5" r="2.5"/><circle cx="18.5" cy="18.5" r="2.5"/></svg>
          </div>
          <div class="brand-text">
            <span class="brand-name">SSW Automation</span>
            <span class="brand-sub">Operações GIA</span>
          </div>
        </div>

        <nav class="nav-pills">
          <button class="nav-btn active-blue" id="tab-081" onclick="trocarAba('/081', this, 'blue')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>
            <span class="lbl">081 CTRCs</span>
            <span class="run-badge" id="run-081"></span>
          </button>
          <button class="nav-btn" id="tab-036" onclick="trocarAba('/036', this, 'violet')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/></svg>
            <span class="lbl">036 Relatório</span>
            <span class="run-badge" id="run-036"></span>
          </button>
          <button class="nav-btn" id="tab-admin" onclick="trocarAba('/admin', this, 'green')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.85 1 1.51 1H21a2 2 0 1 1 0 4h-.09c-.66 0-1.25.4-1.51 1z"/></svg>
            <span class="lbl">Configurações &amp; Sessão</span>
          </button>
        </nav>
      </div>

      <div class="topbar-right">
        <button class="btn-stop-global" id="btn-stop-global" onclick="pararTudo()" title="Interromper imediatamente a automação em execução">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><rect x="4" y="4" width="16" height="16" rx="2"/></svg>
          <span id="btn-stop-global-txt">Parar Agora</span>
        </button>

        <div class="session-pill" id="session-pill" onclick="irParaAdmin()" title="Clique para gerenciar a sessão do SSW">
          <span class="status-dot" id="ssw-dot"></span>
          <span class="txt" id="ssw-txt">Verificando SSW...</span>
        </div>
      </div>
    </header>

    <div class="frame-wrap">
      <iframe id="frame" src="/081"></iframe>
    </div>
  </div>

  <script>
    function trocarAba(url, btn, cor) {
      document.getElementById("frame").src = url;
      document.querySelectorAll(".nav-btn").forEach(b => { b.className = "nav-btn"; });
      btn.classList.add("active-" + cor);
    }

    function irParaAdmin() {
      const btn = document.getElementById("tab-admin");
      trocarAba('/admin', btn, 'green');
    }

    async function atualizarResumoGlobal() {
      try {
        const r = await fetch('/api/resumo_global');
        const d = await r.json();

        document.getElementById('run-081').classList.toggle('show', !!d.rodando_081);
        document.getElementById('run-036').classList.toggle('show', !!d.rodando_036);

        const dot = document.getElementById('ssw-dot');
        const txt = document.getElementById('ssw-txt');
        if (d.ssw_ativo) {
          dot.className = 'status-dot ok';
          txt.textContent = d.ssw_login_em ? `SSW Ativo (${d.ssw_login_em})` : 'SSW Ativo';
        } else {
          dot.className = 'status-dot err';
          txt.textContent = 'SSW Expirado';
        }

        const qualquerRodando = d.rodando_081 || d.rodando_036;
        const qualquerParando = d.parando_081 || d.parando_036;
        const btnStop = document.getElementById('btn-stop-global');
        const btnStopTxt = document.getElementById('btn-stop-global-txt');
        btnStop.classList.toggle('show', qualquerRodando);
        btnStop.disabled = qualquerParando;
        btnStopTxt.textContent = qualquerParando ? 'Parando...' : 'Parar Agora';
      } catch (e) {}
    }

    async function pararTudo() {
      const btn = document.getElementById('btn-stop-global');
      btn.disabled = true;
      document.getElementById('btn-stop-global-txt').textContent = 'Parando...';
      try {
        await fetch('/api/parar_tudo', { method: 'POST' });
        setTimeout(atualizarResumoGlobal, 400);
      } catch (e) {}
    }

    atualizarResumoGlobal();
    setInterval(atualizarResumoGlobal, 2500);
  </script>
</body>
</html>'''


# ─────────────────────────────────────────────────────
#  INICIALIZAÇÃO
# ─────────────────────────────────────────────────────
def main():
    agendamentos = carregar_config()
    reconstruir_scheduler(agendamentos)

    agendamentos_036 = carregar_config_036()
    reconstruir_scheduler_036(agendamentos_036)

    scheduler.add_job(
        keepalive_ssw_job,
        IntervalTrigger(minutes=8),
        id="keepalive_ssw",
        name="SSW Keep-Alive Ping",
        replace_existing=True,
    )

    scheduler.start()

    adicionar_log(f"[SERVIDOR] Iniciado em {get_agora().strftime('%d/%m/%Y %H:%M:%S')}")
    if agendamentos:
        adicionar_log(f"[AGENDA] 081: {len(agendamentos)} horário(s) configurado(s) ({agendamentos[0]['hora']} – {agendamentos[-1]['hora']})")

    adicionar_log_036(f"[SERVIDOR] Iniciado em {get_agora().strftime('%d/%m/%Y %H:%M:%S')}")
    if agendamentos_036:
        adicionar_log_036(f"[AGENDA] 036: {len(agendamentos_036)} horário(s) configurado(s) ({agendamentos_036[0]['hora']} – {agendamentos_036[-1]['hora']})")

    print("\n" + "=" * 50)
    print("  AUTOMACAO SSW - Servidor Iniciado")
    print("  Acesse: http://localhost:5000")
    print("=" * 50 + "\n")

    app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
