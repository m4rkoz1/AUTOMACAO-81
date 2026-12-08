"""
===========================================================
  LOGIN SSW COMPARTILHADO (automações 081 e 036)

  Funções usadas pelas automações:
   - preencher_credenciais(): preenche GIA / CPF / usuário / senha
     conferindo se cada valor realmente entrou no campo.
   - clicar_play(): clica no botão ► de Login (a[id="5"]),
     com fallback via JavaScript.
   - abrir_login_manual(): quando o login automático não passa
     (ex.: reCAPTCHA), abre o navegador visível no display :99
     (noVNC) e espera o usuário concluir o login manualmente.
===========================================================
"""

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).parent
STORAGE_FILE = BASE_DIR / "storage_state.json"

TIMEOUT_LOGIN_MANUAL_S = 600
_URL_MENU = "https://tms.ssw.inf.br/bin/menu01"

_JS_PREENCHER = """
(el, v) => {
    el.focus();
    el.value = v;
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
}
"""


async def _valor_do_campo(page, seletor):
    try:
        return await page.input_value(seletor, timeout=3_000)
    except Exception:
        return None


async def preencher_credenciais(page, cfg, log_fn) -> bool:
    """Preenche os 4 campos do login conferindo se o valor realmente entrou."""
    campos = [
        ('input[name="f1"]', cfg["dominio"], "Dominio", True),
        ('input[name="f2"]', cfg["cpf"], "CPF", True),
        ('input[name="f3"]', cfg["usuario"], "Usuario", True),
        ('input[name="f4"]', cfg["senha"], "Senha", False),
    ]

    tudo_ok = True
    for seletor, valor, nome, mostrar in campos:
        try:
            await page.wait_for_selector(seletor, state="visible", timeout=20_000)
        except Exception:
            log_fn(f"⚠ Campo {nome} ({seletor}) não apareceu na tela de login.")
            tudo_ok = False
            continue

        try:
            await page.fill(seletor, valor, timeout=5_000)
        except Exception as e_fill:
            log_fn(f"⚠ fill do campo {nome} falhou ({e_fill}) — tentando via JavaScript...")

        if await _valor_do_campo(page, seletor) != valor:
            try:
                await page.eval_on_selector(seletor, _JS_PREENCHER, valor)
            except Exception as e_js:
                log_fn(f"⚠ JavaScript do campo {nome} falhou: {e_js}")
                tudo_ok = False
                continue

        if await _valor_do_campo(page, seletor) == valor:
            log_fn(f"✔ {nome} preenchido" + (f" ({valor})" if mostrar else ""))
        else:
            log_fn(f"⚠ {nome} não ficou preenchido na tela de login.")
            tudo_ok = False

    return tudo_ok


async def tem_recaptcha(page) -> bool:
    """Indica se a tela de login exige reCAPTCHA (login automático impossível)."""
    try:
        return await page.evaluate(
            """() => !!document.querySelector('.g-recaptcha, iframe[src*="recaptcha"], #g-recaptcha')"""
        )
    except Exception:
        return False


async def clicar_play(page, log_fn) -> bool:
    """Clica no botão ► de Login (a[id="5"]) com fallback via JavaScript."""
    log_fn('Clicando no botão ► de Login (a[id="5"])...')

    try:
        await page.click('a[id="5"]', force=True, timeout=10_000)
        log_fn("✔ Clique no ► realizado")
        return True
    except Exception as e_clique:
        log_fn(f"⚠ Clique no ► falhou ({e_clique}) — tentando via JavaScript...")

    try:
        resultado = await page.evaluate(
            """() => {
                const btn = document.getElementById('5') || document.querySelector('a[id="5"]');
                if (!btn) return 'botao-nao-encontrado';
                try { btn.focus(); } catch (e) {}
                btn.click();
                return 'ok';
            }"""
        )
        if resultado == "ok":
            log_fn("✔ ► acionado via JavaScript")
            return True
        log_fn(f"⚠ Botão ► não encontrado na página ({resultado})")
    except Exception as e_js:
        log_fn(f"⚠ JavaScript do ► falhou: {e_js}")

    return False


async def _disparar_navegador_manual(log_fn) -> bool:
    """Sobe o navegador visível no display :99 (noVNC) para o login manual."""
    try:
        import httpx
        resposta = httpx.post("http://127.0.0.1:5000/api/ssw/abrir_navegador", timeout=10.0)
        if resposta.status_code == 200 and resposta.json().get("ok"):
            log_fn("✔ Navegador manual iniciado pelo servidor (aba Admin → Abrir Navegador).")
            return True
    except Exception:
        pass

    script = BASE_DIR / "ssw_vnc_login.py"
    if not script.exists():
        log_fn("⚠ Script ssw_vnc_login.py não encontrado — login manual indisponível.")
        return False

    try:
        python_bin = "/opt/automacao/venv/bin/python"
        if not os.path.exists(python_bin):
            python_bin = sys.executable
        subprocess.Popen([python_bin, "-u", str(script)], cwd=str(BASE_DIR))
        log_fn("✔ Navegador manual iniciado (display :99).")
        return True
    except Exception as e:
        log_fn(f"⚠ Não foi possível abrir o navegador manual: {e}")
        return False


async def abrir_login_manual(context, log_fn, timeout_s=TIMEOUT_LOGIN_MANUAL_S) -> bool:
    """
    Abre o navegador visível (noVNC) e aguarda o usuário concluir o login
    manualmente. Quando o ssw_vnc_login.py salva a nova sessão em
    storage_state.json, aplica os cookies no contexto atual.
    """
    mtime_antes = STORAGE_FILE.stat().st_mtime if STORAGE_FILE.exists() else 0

    log_fn("⚠ Login automático não concluiu — abrindo navegador para login manual (reCAPTCHA)...")
    if not await _disparar_navegador_manual(log_fn):
        return False

    log_fn(f"👉 Resolva o reCAPTCHA e clique em ► no navegador. Aguardando até {timeout_s // 60} minutos...")

    inicio = time.time()
    while time.time() - inicio < timeout_s:
        await asyncio.sleep(5)
        if not STORAGE_FILE.exists() or STORAGE_FILE.stat().st_mtime <= mtime_antes:
            continue

        await asyncio.sleep(2)
        try:
            with open(STORAGE_FILE, "r", encoding="utf-8") as f:
                dados = json.load(f)
            cookies = dados.get("cookies") or []
            if cookies:
                await context.add_cookies(cookies)
                log_fn("✔ Sessão do login manual capturada.")
                return True
        except Exception as e:
            log_fn(f"⚠ Falha ao aplicar a sessão do login manual: {e}")
            return False

    log_fn("⚠ Tempo esgotado aguardando o login manual.")
    return False


async def validar_sessao_manual(page, log_fn) -> bool:
    """Depois do login manual, confirma se a sessão já acessa o menu do SSW."""
    try:
        await page.goto(_URL_MENU, wait_until="domcontentloaded", timeout=30_000)
        await asyncio.sleep(1)
    except Exception as e:
        log_fn(f"⚠ Erro ao validar a sessão manual: {e}")
        return False

    if "ssw0422" not in page.url:
        log_fn(f"✔ Login manual OK → URL: {page.url}")
        return True

    log_fn("⚠ Login manual não foi concluído no navegador.")
    return False
