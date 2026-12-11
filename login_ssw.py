"""
===========================================================
  LOGIN SSW COMPARTILHADO (automações 081 e 036)

  Funções usadas pelas automações:
   - sessao_ativa(): valida de verdade se a sessão atual
     acessa o menu01 do SSW (HTTP 200 + campo de filial,
     evitando falso-positivo quando o SSW retorna 404).
   - preencher_credenciais(): preenche GIA / CPF / usuário / senha
     conferindo se cada valor realmente entrou no campo e
     mantendo "Lembrar CPF" marcado.
   - clicar_play(): localiza e clica no botão ► de Login
     independentemente do ID (a[id="6"], a[id="5"], etc.).
   - tentar_login_automatico(): tenta logar automaticamente
     preservando os cookies de dispositivo confiável (SMS /
     remember) e salva storage_state.json se conseguir.
   - abrir_login_manual(): somente quando o login automático
     não consegue (ex.: novo código SMS ou reCAPTCHA), abre
     o navegador visível no display :99 (noVNC) e aguarda o
     usuário concluir manualmente.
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


async def sessao_ativa(page, log_fn=None) -> bool:
    """
    Verifica de forma rigorosa se a sessão do SSW está realmente autenticada.
    Quando a sessão de 24h expira, o SSW retorna HTTP 404 em /bin/menu01 sem
    redirecionar para ssw0422 — portanto checamos status HTTP, texto de erro
    e presença real do campo de filial do menu principal.
    """
    try:
        if log_fn:
            log_fn("Verificando se já existe sessão ativa...")
        resp = await page.goto(_URL_MENU, wait_until="domcontentloaded", timeout=15_000)
        status = resp.status if resp else 0
        await asyncio.sleep(1)

        if status != 200:
            if log_fn:
                log_fn(f"ℹ Sessão expirada ou inativa (HTTP {status} em {page.url}).")
            return False

        if "ssw0422" in page.url:
            if log_fn:
                log_fn("ℹ Redirecionado para tela de login (ssw0422).")
            return False

        check = await page.evaluate(
            """() => {
                const txt = (document.body && document.body.innerText) ? document.body.innerText : '';
                const temErro404 = txt.includes('Página não encontrada') || txt.includes('404') && txt.length < 300;
                const temMenu = !!(
                    document.querySelector('input[id="2"]') ||
                    document.querySelector('input[name="f2"]') ||
                    document.querySelector('input[id="3"]')
                );
                return { temErro404, temMenu };
            }"""
        )
        if check.get("temErro404") or not check.get("temMenu"):
            if log_fn:
                log_fn(f"ℹ Menu SSW não carregou (sessão expirada). URL: {page.url}")
            return False

        if log_fn:
            log_fn(f"✔ Sessão já ativa/autenticada → URL: {page.url}")
        return True
    except Exception as e:
        if log_fn:
            log_fn(f"ℹ Falha ao verificar sessão ativa ({e}) — será feito novo login.")
        return False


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

    # Garante checkbox "Lembrar CPF" marcado para preservar cookie remember
    try:
        chk = page.locator('input[name="f7"][type="checkbox"]')
        if await chk.count() > 0 and not await chk.is_checked():
            await chk.check(force=True)
    except Exception:
        pass

    return tudo_ok


async def tem_recaptcha(page) -> bool:
    """Indica se a tela de login exige reCAPTCHA visível."""
    try:
        return await page.evaluate(
            """() => {
                const el = document.querySelector('.g-recaptcha, iframe[src*="recaptcha"], #g-recaptcha');
                if (!el) return false;
                const st = window.getComputedStyle(el);
                return st.display !== 'none' && st.visibility !== 'hidden' && el.offsetHeight > 0;
            }"""
        )
    except Exception:
        return False


async def tem_campo_sms_visivel(page) -> bool:
    """Indica se o SSW exibiu o campo de código SMS (f5) aguardando digitação."""
    try:
        return await page.evaluate(
            """() => {
                const f5 = document.querySelector('input[name="f5"]');
                if (!f5) return false;
                const st = window.getComputedStyle(f5);
                const visivel = st.visibility !== 'hidden' && st.display !== 'none' && !f5.readOnly && !f5.disabled;
                return visivel;
            }"""
        )
    except Exception:
        return False


async def clicar_play(page, log_fn) -> bool:
    """
    Clica no botão ► de Login (atualmente a[id="6"] com onclick ajaxEnvia('L', 0)),
    usando seletores resilientes caso o SSW mude o ID novamente.
    """
    seletores = [
        'a.imglnk[onclick*="ajaxEnvia(\'L\'"]',
        'a.imglnk:has-text("►")',
        'a[id="6"]',
        'a[id="5"]',
    ]

    for sel in seletores:
        try:
            loc = page.locator(sel)
            if await loc.count() > 0:
                log_fn(f"Clicando no botão ► de Login ({sel})...")
                await loc.first.click(force=True, timeout=8_000)
                log_fn(f"✔ Clique no ► realizado ({sel})")
                return True
        except Exception as e_clique:
            log_fn(f"⚠ Clique em {sel} falhou ({e_clique}) — tentando próximo método...")

    try:
        resultado = await page.evaluate(
            """() => {
                const links = Array.from(document.querySelectorAll('a.imglnk, a'));
                const btn = links.find(a =>
                    (a.getAttribute('onclick') || '').includes("ajaxEnvia('L'") ||
                    (a.textContent || '').includes('►')
                );
                if (btn) {
                    try { btn.focus(); } catch (e) {}
                    btn.click();
                    return 'ok-link:' + (btn.id || 'sem-id');
                }
                if (typeof ajaxEnvia === 'function') {
                    ajaxEnvia('L', 0);
                    return 'ok-ajaxEnvia';
                }
                return 'botao-nao-encontrado';
            }"""
        )
        if resultado.startswith("ok"):
            log_fn(f"✔ ► acionado via JavaScript ({resultado})")
            return True
        log_fn(f"⚠ Botão ► não encontrado na página ({resultado})")
    except Exception as e_js:
        log_fn(f"⚠ JavaScript do ► falhou: {e_js}")

    return False


async def tentar_login_automatico(page, context, cfg, log_fn, screenshot_fn=None) -> tuple[bool, str]:
    """
    Tenta autenticar automaticamente no SSW reaproveitando os cookies do contexto
    atual (incluindo o cookie 'remember' gerado pelo código SMS).
    Retorna (sucesso: bool, motivo_falha: str).
    """
    log_fn(f"Abrindo tela de login automático: {cfg['url_login']}")
    resp = await page.goto(cfg["url_login"], wait_until="domcontentloaded", timeout=30_000)
    if resp and resp.status >= 400:
        log_fn(f"⚠ Resposta HTTP na tela de login: {resp.status}")

    try:
        await page.wait_for_load_state("networkidle", timeout=12_000)
    except Exception:
        pass

    log_fn("Preenchendo credenciais para login automático...")
    await preencher_credenciais(page, cfg, log_fn)

    if await tem_recaptcha(page):
        log_fn("⚠ reCAPTCHA presente na tela de login — necessário auxílio manual.")
        if screenshot_fn:
            await screenshot_fn(page, "ERRO_login_recaptcha")
        return False, "reCAPTCHA exigido na tela de login"

    if not await clicar_play(page, log_fn):
        if screenshot_fn:
            await screenshot_fn(page, "ERRO_login_botao")
        return False, "Botão de login (►) não encontrado"

    if screenshot_fn:
        await screenshot_fn(page, "01a_login_preenchido")

    # Aguarda sair de ssw0422, ou detectar pedido de SMS / reCAPTCHA / mensagem de erro
    err_msg = ""
    pediu_sms = False
    pediu_recaptcha = False
    limite = time.time() + 25

    while time.time() < limite:
        if "ssw0422" not in page.url:
            break

        if await tem_campo_sms_visivel(page):
            pediu_sms = True
            break

        if await tem_recaptcha(page):
            pediu_recaptcha = True
            break

        try:
            err_msg = await page.evaluate(
                """() => {
                    const el = document.getElementById('errormsg');
                    if (el && el.innerText.trim()) return el.innerText.trim();
                    return '';
                }"""
            )
            if err_msg:
                break
        except Exception:
            pass

        await asyncio.sleep(0.5)

    if "ssw0422" not in page.url:
        # Confirma que a nova sessão realmente acessa o menu01
        await asyncio.sleep(1.5)
        if await sessao_ativa(page, log_fn):
            log_fn(f"✔ Login automático concluído com sucesso → URL: {page.url}")
            if screenshot_fn:
                await screenshot_fn(page, "01_pos_login")
            if context:
                try:
                    await context.storage_state(path=str(STORAGE_FILE))
                    log_fn("✔ Nova sessão salva com sucesso em storage_state.json.")
                except Exception as e_save:
                    log_fn(f"⚠ Não foi possível salvar storage_state: {e_save}")
            return True, ""

    if screenshot_fn:
        await screenshot_fn(page, "ERRO_login")

    if pediu_sms:
        log_fn("⚠ SSW solicitou novo código SMS (campo f5 visível) — será solicitado auxílio manual.")
        return False, "Código SMS solicitado pelo SSW"
    if pediu_recaptcha:
        log_fn("⚠ SSW solicitou reCAPTCHA após enviar credenciais — será solicitado auxílio manual.")
        return False, "reCAPTCHA solicitado pelo SSW"
    if err_msg:
        log_fn(f"⚠ SSW retornou aviso no login automático: {err_msg}")
        return False, err_msg

    return False, "Não saiu da tela de login (ssw0422)"


async def renovar_sessao_automaticamente(cfg, log_fn=None) -> tuple[bool, str]:
    """
    Executa apenas a tentativa de login automático em modo headless (sem abrir
    navegador manual) para renovar o storage_state.json quando a sessão de 24h expira.
    """
    from playwright.async_api import async_playwright

    def _log(msg):
        if log_fn:
            log_fn(msg)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
            ],
        )
        context_kwargs = {
            "viewport": {"width": 1400, "height": 900},
            "ignore_https_errors": True,
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            "locale": "pt-BR",
        }
        if STORAGE_FILE.exists():
            context_kwargs["storage_state"] = str(STORAGE_FILE)

        context = await browser.new_context(**context_kwargs)
        page = await context.new_page()
        page.on("dialog", lambda dialog: asyncio.create_task(dialog.accept()))

        try:
            if await sessao_ativa(page, _log):
                return True, "Sessão já está ativa."
            return await tentar_login_automatico(page, context, cfg, _log)
        finally:
            await browser.close()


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
    manualmente (código SMS ou reCAPTCHA). Quando o ssw_vnc_login.py salva a
    nova sessão em storage_state.json, aplica os cookies no contexto atual.
    """
    mtime_antes = STORAGE_FILE.stat().st_mtime if STORAGE_FILE.exists() else 0

    log_fn("⚠ Login automático não concluiu — solicitando auxílio manual (SMS / reCAPTCHA)...")
    if not await _disparar_navegador_manual(log_fn):
        return False

    log_fn(f"👉 Acesse a aba Admin e conclua o login (SMS ou reCAPTCHA) no navegador. Aguardando até {timeout_s // 60} minutos...")

    inicio = time.time()
    try:
        while time.time() - inicio < timeout_s:
            await asyncio.sleep(2)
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
    except asyncio.CancelledError:
        log_fn("⛔ Espera por login manual interrompida pelo usuário.")
        try:
            subprocess.run(["pkill", "-f", "ssw_vnc_login.py"], capture_output=True)
        except Exception:
            pass
        raise

    log_fn("⚠ Tempo esgotado aguardando o login manual.")
    return False


async def validar_sessao_manual(page, log_fn) -> bool:
    """Depois do login manual, confirma se a sessão já acessa o menu do SSW."""
    if await sessao_ativa(page, log_fn):
        log_fn(f"✔ Login manual OK → URL: {page.url}")
        return True

    log_fn("⚠ Login manual não foi concluído no navegador.")
    return False
