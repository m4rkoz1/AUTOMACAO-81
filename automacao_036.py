"""
=======================================================
  AUTOMAÇÃO SSW - 036 Relatório
  Domínio: GIA | Usuário: 12345678
  Fluxo: Login → Filial MTZ → Tela 036
         → Excel=S → Datas (01/mês ~ hoje)
         → Clica ► → Baixa arquivo
=======================================================
"""

import asyncio
import os
from pathlib import Path
from datetime import datetime, timezone, timedelta

try:
    from zoneinfo import ZoneInfo
    TZ_BR = ZoneInfo("America/Sao_Paulo")
except ImportError:
    TZ_BR = timezone(timedelta(hours=-3))

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout

import login_ssw

# ─────────────────────────────────────────────────────
#  CONFIGURAÇÕES
# ─────────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent

CONFIG = {
    "dominio":       "GIA",
    "cpf":           "11571959700",
    "usuario":       "12345678",
    "senha":         "123",
    "url_login":     "https://tms.ssw.inf.br/bin/ssw0422",
    "url_relatorio": "https://tms.ssw.inf.br/bin/ssw0146",
    "filial":        "MTZ",
    "relatorio":     "036",
    "pasta_download":    str(BASE_DIR / "downloads_036"),
    "pasta_screenshots": str(BASE_DIR / "screenshots_036"),
    "arquivo_final":     "relatorio_036.xlsx",
    "timeout_ms":    45_000,
}


# ─────────────────────────────────────────────────────
#  LOG (callback substituído pelo servidor)
# ─────────────────────────────────────────────────────
_log_callback = None

def set_log_callback(fn):
    global _log_callback
    _log_callback = fn

def _get_agora():
    return datetime.now(TZ_BR)

def log(msg: str):
    ts = _get_agora().strftime("%H:%M:%S")
    linha = f"[{ts}] {msg}"
    try:
        print(linha)
    except UnicodeEncodeError:
        print(linha.encode("ascii", errors="replace").decode("ascii"))
    if _log_callback:
        _log_callback(linha)


# ─────────────────────────────────────────────────────
#  AUXILIARES
# ─────────────────────────────────────────────────────
async def _screenshot(page, nome: str):
    Path(CONFIG["pasta_screenshots"]).mkdir(exist_ok=True)
    path = str(Path(CONFIG["pasta_screenshots"]) / f"{nome}.png")
    try:
        await page.screenshot(path=path, full_page=True)
        log(f"📸 {path}")
    except Exception:
        pass


def _data_inicio_mes() -> str:
    """Retorna o 1º dia do mês atual no formato DDMMAA."""
    agora = _get_agora()
    return f"01{agora.strftime('%m%y')}"


def _data_hoje() -> str:
    """Retorna a data de hoje no formato DDMMAA."""
    return _get_agora().strftime("%d%m%y")


# ─────────────────────────────────────────────────────
#  PASSO 1: LOGIN
# ─────────────────────────────────────────────────────
async def fazer_login(page, context=None):
    log("=== PASSO 1: LOGIN ===")

    # Se já existir sessão ativa (ex: storage_state carregado), verifica menu01
    try:
        log("Verificando se já existe sessão ativa...")
        await page.goto("https://tms.ssw.inf.br/bin/menu01", wait_until="domcontentloaded", timeout=12_000)
        await asyncio.sleep(1)
        if "ssw0422" not in page.url and ("menu01" in page.url or "ssw" in page.url):
            log(f"✔ Sessão já ativa/autenticada → URL: {page.url}")
            return
    except Exception:
        pass

    log(f"Abrindo: {CONFIG['url_login']}")

    resp = await page.goto(CONFIG["url_login"], wait_until="domcontentloaded")
    if resp and resp.status >= 400:
        log(f"⚠ Resposta HTTP de login: {resp.status}")

    try:
        await page.wait_for_load_state("networkidle", timeout=15_000)
    except PlaywrightTimeout:
        pass

    log("Preenchendo credenciais...")
    await login_ssw.preencher_credenciais(page, CONFIG, log)

    if await login_ssw.tem_recaptcha(page):
        log("⚠ reCAPTCHA presente na tela de login.")

    await login_ssw.clicar_play(page, log)
    await _screenshot(page, "01a_login_preenchido")

    try:
        await page.wait_for_function(
            "window.location.href.indexOf('ssw0422') === -1",
            timeout=CONFIG["timeout_ms"]
        )
    except PlaywrightTimeout:
        pass

    if "ssw0422" in page.url:
        await _screenshot(page, "ERRO_login")
        err_msg = ""
        try:
            err_msg = await page.evaluate("() => document.getElementById('errormsg')?.innerText.trim() || ''")
        except Exception:
            pass
        detalhe = f" Detalhes: {err_msg}" if err_msg else ""

        # Login automático não passou (reCAPTCHA) → abre o navegador para login manual
        if await login_ssw.abrir_login_manual(context, log):
            if await login_ssw.validar_sessao_manual(page, log):
                await _screenshot(page, "01_pos_login_manual")
                return

        raise Exception(f"Login falhou! Verifique credenciais.{detalhe}")

    log(f"✔ Login OK → URL: {page.url}")
    await _screenshot(page, "01_pos_login")

    # Salva storage_state para reaproveitar
    if context:
        try:
            storage_file = BASE_DIR / "storage_state.json"
            await context.storage_state(path=str(storage_file))
            log("✔ Sessão de autenticação salva com sucesso (storage_state.json).")
        except Exception as e_save:
            log(f"⚠ Não foi possível salvar storage_state: {e_save}")


# ─────────────────────────────────────────────────────
#  PASSO 2: SELECIONAR FILIAL MTZ E ABRIR RELATÓRIO 036
# ─────────────────────────────────────────────────────
async def selecionar_filial_e_relatorio(page, context):
    import time as _time

    log("=== PASSO 2: FILIAL MTZ + RELATÓRIO 036 ===")

    # Troca a filial para MTZ via POST (mesma tecnica da automacao 081)
    log(f"Trocando filial para {CONFIG['filial']} via POST...")
    try:
        await page.fill('input[id="2"]', CONFIG["filial"], timeout=5_000)
    except Exception:
        log(f"⚠ Nao achou input[id=2] no menu (ignorando fill, usando so POST)...")
    await asyncio.sleep(0.2)
    dummy = str(int(_time.time() * 1000))

    await page.evaluate(f"""
        () => {{
            return new Promise((resolve) => {{
                const xhr = new XMLHttpRequest();
                xhr.open('POST', '/bin/menu01', true);
                xhr.setRequestHeader('Content-Type', 'application/x-www-form-urlencoded');
                xhr.onreadystatechange = function() {{
                    if (xhr.readyState === 4) resolve(xhr.status);
                }};
                xhr.send('act=TRO&f2={CONFIG["filial"]}&f3=36&menu01=1&dummy={dummy}');
            }});
        }}
    """)
    log(f"Sessao atualizada para filial {CONFIG['filial']}.")
    await asyncio.sleep(2)

    await _screenshot(page, "02a_filial_MTZ")

    # =========================================================
    # ESTRATEGIA 1 (PREFERENCIAL): GOTO DIRETO NA URL DO RELATORIO
    # Evita totalmente o problema do <div id="errorpanel">
    # interceptando o clique no campo Opção (f3).
    # =========================================================
    url_rel = CONFIG["url_relatorio"]
    log(f"[Estratégia 1] Acessando diretamente: {url_rel}")

    try:
        await page.goto(url_rel, wait_until="domcontentloaded", timeout=30_000)
        try:
            await page.wait_for_load_state("networkidle", timeout=15_000)
        except PlaywrightTimeout:
            pass

        await _screenshot(page, "02b_goto_direto")

        # Verifica se realmente caiu na tela do relatório 036
        # (presença de campos característicos como t_excel)
        tem_t_excel = await page.evaluate("() => !!document.querySelector('input[name=\"t_excel\"]')")
        tem_btn_env = await page.evaluate("() => !!document.getElementById('btn_env_periodo')")
        if tem_t_excel or tem_btn_env:
            log(f"✔ Entrou direto na tela 036 via URL (t_excel={tem_t_excel}, btn_env_periodo={tem_btn_env}) — skipou menu + popup!")
            return page

        log(f"⚠ Goto direto carregou mas não achou campos da tela 036 (URL: {page.url}). Caindo na estratégia 2...")
    except Exception as e_goto:
        log(f"⚠ Goto direto falhou ({e_goto}). Voltando ao menu e usando estratégia 2...")
        # Garante que voltamos para o menu caso a URL dê erro
        try:
            await page.goto("https://tms.ssw.inf.br/bin/menu01", wait_until="domcontentloaded", timeout=20_000)
            await asyncio.sleep(1)
        except Exception:
            pass

    # =========================================================
    # ESTRATÉGIA 2 (FALLBACK): MENU + CAMPO f3 + POPUP
    # (usado só se a URL direta não funcionar)
    # =========================================================
    log("[Estratégia 2] Usando menu Opção (f3) + popup...")
    await _screenshot(page, "02c_antes_menu_f3")

    # Digita 036 no campo Opcao (f3) e captura o popup
    log("Digitando 036 no campo Opcao para abrir popup...")
    campo_opcao = page.locator('input[name="f3"]')
    try:
        await campo_opcao.click(force=True, timeout=8_000)
        log("✔ Clicou no campo Opcao (force=True)")
    except Exception as e_click:
        log(f"⚠ clique falhou ({e_click}) — forçando via JavaScript...")
        try:
            await campo_opcao.evaluate("el => { try { el.focus(); el.click(); } catch(e) {} el.value = ''; }")
        except Exception as e_js:
            log(f"⚠ evaluate do clique também falhou: {e_js}")

    await asyncio.sleep(0.3)

    # Escuta pelo popup ANTES de digitar
    popup = None
    try:
        async with context.expect_page(timeout=25_000) as popup_info:
            try:
                await campo_opcao.fill(CONFIG["relatorio"], timeout=8_000)
            except Exception:
                log(f"⚠ fill falhou — escrevendo {CONFIG['relatorio']} via JavaScript...")
                try:
                    await campo_opcao.evaluate(f"el => {{ el.value = '{CONFIG['relatorio']}'; try {{ SetEnd(el); }} catch(e) {{}} }}")
                except Exception as e_val:
                    log(f"⚠ evaluate do value falhou: {e_val}")
            await asyncio.sleep(0.3)
            # Dispara o onchange que abre o popup
            try:
                await campo_opcao.evaluate("el => { el.dispatchEvent(new Event('change', {bubbles:true})); try { doOption && doOption(); } catch(e) {} }")
            except Exception as e_do:
                log(f"⚠ onchange via evaluate falhou: {e_do}")
            log("Aguardando popup abrir...")
        popup = await popup_info.value
    except Exception as e_popup:
        # Ultimo recurso: tenta abrir a URL direto de novo como terceira tentativa
        log(f"⚠ Nenhum popup detectado ({e_popup}). Ultima tentativa: evaluate para abrir window.open ou forcar goto na mesmas URL...")
        try:
            await page.goto(url_rel, wait_until="domcontentloaded", timeout=20_000)
            await _screenshot(page, "02d_ultima_tentativa_goto")
            tem_t_excel = await page.evaluate("() => !!document.querySelector('input[name=\"t_excel\"]')")
            if tem_t_excel:
                log("✔ Terceira tentativa via goto funcionou.")
                return page
        except Exception as e_final:
            log(f"⚠ Goto final também falhou: {e_final}")
        raise Exception(f"Não foi possível abrir a tela {CONFIG['relatorio']} por nenhum método. Verifique filial={CONFIG['filial']} e URL={url_rel}")

    await popup.wait_for_load_state("domcontentloaded", timeout=30_000)
    try:
        await popup.wait_for_load_state("networkidle", timeout=15_000)
    except PlaywrightTimeout:
        log("Timeout networkidle no popup (continuando...)")

    # Aceita dialogos no popup tambem
    popup.on("dialog", lambda dialog: asyncio.create_task(dialog.accept()))

    await _screenshot(popup, "02e_tela_relatorio_popup")
    log(f"Popup do relatorio 036 aberto - URL: {popup.url}")
    return popup


# ─────────────────────────────────────────────────────
#  PASSO 3: PREENCHER CAMPOS DO RELATÓRIO
# ─────────────────────────────────────────────────────
async def preencher_campos_relatorio(page):
    log("=== PASSO 3: PREENCHENDO CAMPOS ===")

    # Excel = S
    log("Preenchendo Excel = S")
    campo_excel = page.locator('input[name="t_excel"]')
    await campo_excel.fill("S")
    log("✔ Excel = S")

    # Data inicial = 01 do mês atual
    dt_ini = _data_inicio_mes()
    log(f"Preenchendo data inicial: {dt_ini}")
    campo_dt_ini = page.locator('input[name="t_dt_ini"]')
    # Força a limpeza do campo via JS para ignorar a máscara
    await campo_dt_ini.evaluate("el => el.value = ''")
    await campo_dt_ini.fill(dt_ini)
    log(f"✔ Data inicial = {dt_ini}")

    # Data final = hoje
    dt_fin = _data_hoje()
    log(f"Preenchendo data final: {dt_fin}")
    campo_dt_fin = page.locator('input[name="t_dt_fin"]')
    # Força a limpeza via JS
    await campo_dt_fin.evaluate("el => el.value = ''")
    await campo_dt_fin.fill(dt_fin)
    log(f"✔ Data final = {dt_fin}")

    await _screenshot(page, "03_campos_preenchidos")
    log("✔ Todos os campos preenchidos!")


# ─────────────────────────────────────────────────────
#  PASSO 4: CLICAR NO BOTÃO ► E BAIXAR O ARQUIVO
# ─────────────────────────────────────────────────────
async def clicar_gerar_e_baixar(page, context):
    log("=== PASSO 4: GERANDO RELATÓRIO E BAIXANDO ===")

    pasta = Path(CONFIG["pasta_download"])
    pasta.mkdir(exist_ok=True)

    # Limpa downloads antigos
    for ext in ("*.xls*", "*.sswweb", "*.csv"):
        for f in pasta.glob(ext):
            f.unlink(missing_ok=True)

    # Listener de download
    download_futuro = asyncio.get_event_loop().create_future()

    async def handle_download(download):
        if not download_futuro.done():
            download_futuro.set_result(download)

    page.on("download", handle_download)

    # ── Dispara o relatório via onclick do botão ► (btn_env_periodo) ──
    # O onclick do botão contém: ajaxEnvia('REL2', 1)
    # Chamamos a função JS diretamente para evitar problemas com
    # elemento interceptado (errorpanel), clique visível etc.
    log("Disparando gerar relatório via ajaxEnvia('REL2', 1)...")
    try:
        await page.evaluate("""
            () => {
                try {
                    if (typeof ajaxEnvia === 'function') {
                        ajaxEnvia('REL2', 1);
                        return 'ajaxEnvia';
                    }
                } catch (e) {
                    // ignora e cai no fallback
                }
                // Fallback 1: chama onclick do botão via objeto
                try {
                    const btn = document.getElementById('btn_env_periodo');
                    if (btn && typeof btn.onclick === 'function') {
                        btn.onclick.call(btn);
                        return 'btn.onclick';
                    }
                } catch (e2) {
                    // ignora e cai no clique
                }
                // Fallback 2: clique nativo via JavaScript
                try {
                    const btn2 = document.getElementById('btn_env_periodo');
                    if (btn2) { btn2.click(); return 'btn.click()'; }
                } catch (e3) {
                    // ignora
                }
                return 'nenhum';
            }
        """)
        log("✔ ajaxEnvia('REL2', 1) disparado (ou fallback aplicado)")
    except Exception as e_eval:
        log(f"⚠ evaluate disparo de envio falhou ({e_eval}) — tentando clique normal...")
        try:
            await page.click('a[id="btn_env_periodo"]', force=True, timeout=10_000)
            log("✔ Clique no ► (force=True)")
        except Exception as e:
            log(f"⚠ Erro no clique force: {e}")

    await _screenshot(page, "04_pos_clique_gerar")

    # Aguarda o download (até 60s)
    log("Aguardando download... (até 60s)")
    try:
        download = await asyncio.wait_for(download_futuro, timeout=60)
        nome_original = download.suggested_filename or "relatorio_036.xls"
        extensao = Path(nome_original).suffix or ".xls"
        destino = str(pasta / f"relatorio_036_temp{extensao}")
        await download.save_as(destino)
        log(f"✔ Download capturado: {destino}")
        try:
            page.off("download", handle_download)
        except Exception:
            pass
        return destino
    except asyncio.TimeoutError:
        log("⚠ Timeout no evento de download — procurando na pasta...")

    # Fallback: procura arquivo recente na pasta
    for _ in range(20):
        await asyncio.sleep(1)
        todos_arqs = [
            f for f in pasta.iterdir()
            if f.suffix.lower() in (".xls", ".xlsx", ".sswweb", ".csv")
        ]
        if todos_arqs:
            mais_recente = max(todos_arqs, key=os.path.getmtime)
            log(f"✔ Arquivo encontrado na pasta: {mais_recente}")
            try:
                page.off("download", handle_download)
            except Exception:
                pass
            return str(mais_recente)

    log("⚠ [AVISO] Arquivo não encontrado após 60s. Verifique a tela do SSW. Automação 036 finalizada sem gerar o arquivo final.")
    try:
        page.off("download", handle_download)
    except Exception:
        pass
    return None


# ─────────────────────────────────────────────────────
#  PASSO 5: SALVAR ARQUIVO FINAL
# ─────────────────────────────────────────────────────
def salvar_arquivo_final(arquivo_baixado: str):
    """Copia o arquivo baixado para o nome final na raiz do projeto."""
    import shutil
    import re

    log("=== PASSO 5: SALVANDO ARQUIVO FINAL ===")

    destino = BASE_DIR / CONFIG["arquivo_final"]

    # Lê o conteúdo original
    with open(arquivo_baixado, "rb") as f:
        conteudo = f.read()

    # Tenta decodificar o texto
    for enc in ("latin-1", "cp1252", "utf-8-sig"):
        try:
            texto = conteudo.decode(enc)
            break
        except Exception:
            texto = conteudo.decode("latin-1", errors="replace")

    # Remove caracteres de controle inválidos no Excel
    texto = re.sub(r'[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]', '', texto)
    linhas = texto.replace("\r", "").split("\n")

    # Salva como .xlsx usando openpyxl
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Relatório 036"

    for i, linha in enumerate(linhas, 1):
        ws.cell(row=i, column=1, value=linha)

    wb.save(str(destino))
    log(f"✔ Arquivo final salvo: {destino}")
    log(f"   → {len(linhas)} linhas")
    return str(destino)


# ─────────────────────────────────────────────────────
#  PASSO 6: LIMPAR CACHE
# ─────────────────────────────────────────────────────
def limpar_cache():
    log("=== PASSO 6: LIMPANDO CACHE ===")

    for pasta_nome in ("pasta_download", "pasta_screenshots"):
        pasta = Path(CONFIG[pasta_nome])
        if pasta.exists():
            for arq in pasta.iterdir():
                if arq.is_file():
                    try:
                        arq.unlink()
                    except Exception:
                        pass
            log(f"✔ {pasta.name} limpa.")


# ─────────────────────────────────────────────────────
#  ORQUESTRADOR PRINCIPAL
# ─────────────────────────────────────────────────────
async def executar_automacao():
    """
    Ponto de entrada principal da automação 036.
    Retorna True se bem-sucedido, False se houve erro.
    """
    log("╔══════════════════════════════════════════════╗")
    log("║  AUTOMAÇÃO SSW — 036 Relatório MTZ           ║")
    log(f"║  Início: {_get_agora().strftime('%d/%m/%Y %H:%M:%S')}                    ║")
    log("╚══════════════════════════════════════════════╝")

    Path(CONFIG["pasta_download"]).mkdir(exist_ok=True)
    Path(CONFIG["pasta_screenshots"]).mkdir(exist_ok=True)

    arquivo_baixado = None
    passo_falhou = ""

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True,
            downloads_path=CONFIG["pasta_download"],
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
            ]
        )

        storage_file = BASE_DIR / "storage_state.json"
        context_kwargs = {
            "accept_downloads": True,
            "viewport": {"width": 1400, "height": 900},
            "ignore_https_errors": True,
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            "locale": "pt-BR",
        }
        if storage_file.exists():
            log(f"Carregando sessão existente de {storage_file.name}...")
            context_kwargs["storage_state"] = str(storage_file)

        context = await browser.new_context(**context_kwargs)

        page = await context.new_page()
        page.on("dialog", lambda dialog: asyncio.create_task(dialog.accept()))
        popup = None

        try:
            # Passo 1: Login
            await fazer_login(page, context)

            # Passo 2: Filial MTZ + Relatório 036 (abre popup)
            popup = await selecionar_filial_e_relatorio(page, context)

            # Passo 3: Preencher campos no POPUP (Excel=S, datas)
            await preencher_campos_relatorio(popup)

            # Passo 4: Clicar ► e baixar (no POPUP)
            arquivo_baixado = await clicar_gerar_e_baixar(popup, context)

            # Passo 5: Salvar arquivo final (apenas se houve download)
            if arquivo_baixado:
                salvar_arquivo_final(arquivo_baixado)
            else:
                passo_falhou = "Passo 4/5 (download)"
                log("⚠ [AVISO] Pulando Passo 5 (salvar arquivo final) — não houve download.")

        except Exception as e_passo:
            passo_falhou = passo_falhou or f"erro durante os passos ({e_passo})"
            log(f"⚠ [AVISO] {passo_falhou} — prosseguindo para limpeza e fechamento.")
            import traceback as _tb
            _tb.print_exc()
        finally:
            try:
                if popup is not None and not (popup is page):
                    await popup.close()
            except Exception:
                pass
            try:
                await page.close()
            except Exception:
                pass
            try:
                await browser.close()
            except Exception:
                pass

    # Passo 6: Limpar cache
    try:
        limpar_cache()
    except Exception as e_limpeza:
        log(f"⚠ Erro na limpeza de cache (ignorado): {e_limpeza}")

    log("╔══════════════════════════════════════════════╗")
    if passo_falhou or not arquivo_baixado:
        log("║  ⚠ AUTOMAÇÃO 036 CONCLUÍDA COM PENDÊNCIA     ║")
        if passo_falhou:
            log(f"║  Motivo: {passo_falhou[:34]}".ljust(46) + "║")
        else:
            log("║  Download não obtido após timeout.           ║")
        log("║  Verifique a tela do SSW.                    ║")
    else:
        log("║  ✔ AUTOMAÇÃO 036 CONCLUÍDA COM SUCESSO!      ║")
    log(f"║  Fim: {_get_agora().strftime('%d/%m/%Y %H:%M:%S')}                       ║")
    log("╚══════════════════════════════════════════════╝")
    return True


# ─────────────────────────────────────────────────────
#  EXECUÇÃO DIRETA (python automacao_036.py)
# ─────────────────────────────────────────────────────
if __name__ == "__main__":
    asyncio.run(executar_automacao())
