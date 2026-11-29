# 📦 Rotas Shopee — Roteirizador Offline de Entregas

> **⚠️ AVISO — PROJETO EM FASE BETA (USO PESSOAL / EXPERIMENTAL)**
>
> Este é um **projeto em fase beta** e **não é voltado para o público em geral**. Ele foi desenvolvido para uso pessoal e experimental em campo e **está sendo melhorado aos poucos**. Interfaces, fluxos e configurações podem mudar entre atualizações, sem garantia de compatibilidade universal ou suporte dedicado.

O **Rotas Shopee** é uma aplicação web (PWA) e servidor Python local pensada para auxiliar entregas no **Lago Sul (Brasília/DF)** com foco em operação **offline-first**: lê planilhas `.xlsx` de romaneio, agrupa pacotes por endereço, otimiza a sequência de paradas considerando a malha viária local (grafo offline em `dados/regioes/lago-sul/`) e permite acompanhar a rota em campo pelo navegador.

---

## 📲 Instalação Rápida no Termux (Android)

### Opção 1: Automática (1 comando)

No **Termux**, cole e execute:

```bash
curl -fsSL https://raw.githubusercontent.com/agatha182/rotas-shopee/master/instalar-termux.sh | bash
```

O script [`instalar-termux.sh`](instalar-termux.sh) instala `python`, `curl` e `unzip`, pede permissão de armazenamento (`termux-setup-storage`), baixa o `.zip` da release `v0.1.0-beta`, extrai em `~/rotas-shopee`, cria `config.json` a partir de `config.example.json` e configura as permissões. Se você já tiver uma instalação anterior, reexecutar o comando preserva `config.json`, `planilhas/` e `relatorios/`.

### Opção 2: Manual (baixando direto o ZIP da release)

```bash
pkg update -y && pkg install -y python curl unzip
termux-setup-storage
curl -fL "https://github.com/agatha182/rotas-shopee/archive/refs/tags/v0.1.0-beta.zip" -o ~/rotas-shopee.zip
unzip -qo ~/rotas-shopee.zip -d ~
mv ~/rotas-shopee-0.1.0-beta ~/rotas-shopee
rm -f ~/rotas-shopee.zip
cd ~/rotas-shopee
cp -n config.example.json config.json
chmod +x rotas-shopee.sh parar-shopee.sh start.sh rotas_shopee.py
./rotas-shopee.sh
```

> **Dica:** na primeira execução de `termux-setup-storage`, o Android pedirá permissão de acesso aos arquivos — aceite para que o app consiga ler seus romaneios em `~/storage/downloads/Romaneio`.

---

## ⚙️ Configuração Inicial

1. Crie o arquivo de configuração local a partir do modelo:
   ```bash
   cp config.example.json config.json
   ```
2. Edite `config.json` com suas preferências:
   - `base_inicial`: defina `nome`, `lat` e `lon` do seu ponto de partida/retorno (no exemplo, usa um ponto genérico no Lago Sul).
   - `caminhos`: ajuste `pasta_romaneio` (ex.: `~/storage/downloads/Romaneio` no Termux/Android), `pasta_planilhas`, `pasta_relatorios` e caminhos de banco SQLite (`banco_padrao`, `banco_termux`).
   - `servidor`: por padrão o aplicativo escuta apenas em `127.0.0.1:8090`.

*(Se `config.json` não existir, o servidor faz fallback automático para `config.example.json` e padrões internos.)*

### Dependências (Offline / Vendorizadas)

O projeto já inclui as dependências necessárias vendorizadas no repositório para funcionar sem internet e sem `pip`:
- **Python (`vendor/`):** `bottle`, `openpyxl` e `et_xmlfile` (também listadas em [`requirements.txt`](requirements.txt)).
- **Frontend (`static/vendor/`):** `leaflet`, `protomaps-leaflet` e `sortablejs`.

Para atualizar os arquivos vendorizados localmente, consulte [`ferramentas/vendorizar.sh`](ferramentas/vendorizar.sh) e [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

---

## 📱 Como Iniciar e Parar o Aplicativo

### No Linux ou no Celular Principal (Termux)

1. Inicie o servidor local:
   ```bash
   ./rotas-shopee.sh
   # ou: bash rotas-shopee.sh
   # ou diretamente: python3 rotas_shopee.py
   ```
2. Abra o navegador em:
   ```text
   http://127.0.0.1:8090
   ```
3. Para verificar status ou encerrar o servidor:
   ```bash
   ./rotas-shopee.sh status
   ./rotas-shopee.sh stop
   # ou: ./parar-shopee.sh
   ```
   *(O script grava o PID em `.rotas-shopee.pid`, verifica o processo `rotas-shopee` antes de encerrar e libera `termux-wake-unlock` quando executado no Termux.)*

### Acesso em Segundo Celular na Rede Local (`--lan` / `0.0.0.0`)

Por segurança, o servidor inicia vinculado apenas a `127.0.0.1` (somente o próprio aparelho). Para acessar a partir de um segundo aparelho na mesma rede Wi-Fi ou Hotspot:

```bash
./rotas-shopee.sh --lan
# ou: python3 rotas_shopee.py --lan
```

Você também pode definir `"host": "0.0.0.0"` em `config.json`. Ao iniciar, o terminal exibirá o endereço IP local detectado (ex.: `http://<IP-do-servidor>:8090`) para abrir no navegador do segundo aparelho e instalar na tela inicial. Os dois aparelhos sincronizam o estado da rota automaticamente via polling.

> **⚠️ Aviso de Segurança:** Ao usar `--lan` ou `"host": "0.0.0.0"`, o servidor HTTP fica acessível para **qualquer dispositivo na mesma rede** sem criptografia TLS. Utilize apenas em hotspot próprio ou Wi-Fi confiável.
>
> Opcionalmente, você pode definir `"api_token"` dentro de `"servidor"` no `config.json` para exigir autenticação nas rotas `/api/*` (via cabeçalho `Authorization: Bearer <token>`, `X-API-Token` ou parâmetro `?token=`). Deixe `""` (vazio) para uso local padrão na interface web.

---

## 📋 Fluxo de Uso e Recursos

### 1. Tela Inicial e Importação
* **Retomada automática:** Se houver uma rota em andamento, o card **🟢 ROTA EM ANDAMENTO — Continuar Rota Atual** aparece no topo.
* **Importar planilha (`.xlsx`):** Toque em **▶ Começar Rota do Dia** para escolher uma planilha listada da pasta configurada ou use **📁 Enviar outra planilha (.xlsx)**.
* **Alertas de endereço/coordenada:** Pacotes fora da área principal ou com possível inconsistência de coordenada são sinalizados na preparação e nos detalhes da parada.

### 2. Preparação da Rota
* Exibe contadores de **Pacotes**, **Paradas**, **Comércios (1º)** e **Distância** estimada, além da pré-visualização no mapa.
* Permite ativar/desativar **🏪 Priorizar Comércios Primeiro** e recalcular a ordem antes de tocar em **🏁 Dar Largada (Iniciar Rota)**.

### 3. Na Rua (Mapa, Lista e Infos)
* **Aba 🗺️ Mapa:**
  * Cartão inferior com a parada atual, botão **🧭 Waze** (1 toque para abrir a navegação) e botão verde **✓ Entregue** (baixa todos os pacotes da parada).
  * Notificação com **Desfazer** caso marque uma ação por engano.
  * Botão flutuante **🔄 Recalcular do GPS** para reotimizar apenas as paradas pendentes a partir da posição atual até o retorno à `Base de Saída`.
* **Aba 📋 Lista e Modal de Detalhes da Parada:**
  * Busca rápida por endereço, quadra ou código SPX e reordenação manual (arrastar e soltar).
  * Controle individual por pacote ou parada: marcar **✓ Entregue**, registrar **❌ Insucesso** com motivo (botão vermelho no modal da parada), **↺ Reativar** item concluído/com insucesso e copiar código SPX.
* **Ajuste Manual de Pino (`📍 Pino`) com Memória:**
  * Nos detalhes da parada, toque em **📍 Pino** para arrastar o marcador ou tocar no ponto exato do mapa (com opção de reotimizar a sequência após salvar).
  * A coordenada corrigida fica salva na memória persistente de endereços para futuras rotas.
* **Opções da Parada (`⚙️`):**
  * Alternar manualmente se a parada é **🏪 Marcar como Comércio**.
  * Adiar entrega: **⏭️ Jogar pro fim da quadra** ou **⏬ Jogar pro fim da rota**.
  * Reorganizar pacotes: **📦 Mover para Parada** específica ou **➕ Separar em nova parada**.
* **Cronômetro Manual de Entregas (`▶ Iniciar` / `⏸ Pausar`):**
  * Disponível no cabeçalho e na aba **ℹ️ Infos** para controlar o tempo ativo de entregas usado no cálculo de ritmo (`/h`) e previsão de término (**ETA**).
* **Comparativo de Rota e Tema:**
  * A aba **ℹ️ Infos** exibe o comparativo entre a distância estimada da **Rota Shopee (Original)** e a **Rota Otimizada**, além das métricas da carga.
  * O botão `🌙` no cabeçalho (ou **🌓 Alternar Tema Claro / Escuro** no menu) alterna entre os modos escuro e claro.

### 4. Modo de Teste (`🧪 Entrar em Modo de Teste`)
* Carrega uma rota de demonstração em banco de dados separado de teste, com relógio acelerado e simulação de GPS, sem alterar suas rotas reais.
* Para encerrar, toque em **Sair do Teste** na faixa superior.

### 5. Encerramento e Histórico de Relatórios
* Ao encerrar a rota, o app gera um resumo e salva relatórios em **CSV** e **JSON** na pasta `relatorios/`.
* Pelo botão **📊 Histórico de Relatórios** (na tela inicial ou no menu), você consulta o resumo de entregas de rotas concluídas e pode baixar os arquivos CSV e JSON.

### 6. Funcionamento Offline de Mapas
* O roteamento e o desenho das vias do Lago Sul funcionam offline usando os arquivos compactados em `dados/regioes/lago-sul/` (`grafo.json.gz` e `malha_viaria.json.gz`).
* Camadas de mapa online (OpenStreetMap) são carregadas quando há conexão; o uso de arquivo vetorial `dados/regioes/<regiao>/mapa.pmtiles` é totalmente opcional.

---

## 🧪 Testes Automatizados

Para executar a suíte de testes unitários com `unittest`:

```bash
python3 -m unittest discover -s tests -v
```

---

## 📄 Licença

Este projeto é distribuído sob a licença **MIT** — veja [`LICENSE`](LICENSE) e [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
