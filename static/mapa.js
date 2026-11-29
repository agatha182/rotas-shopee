/**
 * static/mapa.js:
 * Módulo de mapa com Leaflet, malha viária vetorial offline e PMTiles.
 * Renderiza o mapa da rota e a pré-visualização da preparação com 100% de suporte offline.
 */

let _mapaRota = null;
let _camadaMarcadoresRota = null;
let _camadaLinhaRota = null;
let _marcadorGpsRota = null;
let _resizeObserverRota = null;

let _mapaPrep = null;
let _camadaMarcadoresPrep = null;
let _camadaLinhaPrep = null;
let _resizeObserverPrep = null;

let _malhaViariaCache = null;
let _malhaViariaRegiao = null;
let _listenersTamanhoMapaRegistrados = false;

function garantirTamanhoMapa(mapaInstancia) {
  if (!mapaInstancia || typeof mapaInstancia.invalidateSize !== 'function') return;

  const invalidar = () => {
    if (mapaInstancia && typeof mapaInstancia.invalidateSize === 'function') {
      mapaInstancia.invalidateSize({ pan: false });
    }
  };

  if (typeof requestAnimationFrame === 'function') {
    requestAnimationFrame(invalidar);
  } else {
    invalidar();
  }

  setTimeout(invalidar, 150);
}

if (typeof window !== 'undefined') {
  window.garantirTamanhoMapa = garantirTamanhoMapa;
}

function _elementoMapaVisivel(el) {
  if (!el) return false;
  if (typeof el.getBoundingClientRect === 'function') {
    const rect = el.getBoundingClientRect();
    return Boolean(rect && rect.width > 0 && rect.height > 0);
  }
  return el.offsetParent !== null && el.offsetParent !== undefined;
}

function _atualizarTamanhoMapasVisiveis() {
  if (typeof document === 'undefined') return;
  if (_mapaRota) {
    const elRota = document.getElementById('map-container');
    if (_elementoMapaVisivel(elRota)) {
      garantirTamanhoMapa(_mapaRota);
    }
  }
  if (_mapaPrep) {
    const elPrep = document.getElementById('prep-map-container');
    if (_elementoMapaVisivel(elPrep)) {
      garantirTamanhoMapa(_mapaPrep);
    }
  }
}

function _registrarListenersTamanhoMapa() {
  if (_listenersTamanhoMapaRegistrados) return;
  if (typeof window === 'undefined' || typeof document === 'undefined') return;
  if (typeof window.addEventListener !== 'function' || typeof document.addEventListener !== 'function') return;
  _listenersTamanhoMapaRegistrados = true;

  window.addEventListener('resize', _atualizarTamanhoMapasVisiveis);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      _atualizarTamanhoMapasVisiveis();
    }
  });
}

_registrarListenersTamanhoMapa();

function _escaparMapaHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/**
 * Cria a camada base do mapa:
 * 1. Camada de azulejos (online / cache do navegador)
 * 2. Suporte a Protomaps PMTiles offline se existir de fato
 * 3. Malha viária vetorial do Lago Sul (100% offline, extraída do OSM)
 */
async function configurarCamadasBase(mapaInstancia, regiaoId = 'lago-sul') {
  // 1. Azulejos OpenStreetMap Dark (sem marca d'água de API key)
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19,
    className: 'osm-dark',
    attribution: '',
    errorTileUrl: '' // Suporta modo offline perfeitamente
  }).addTo(mapaInstancia);


  // 2. Protomaps PMTiles (apenas se o arquivo existir)
  if (window.protomapsL && window.protomapsL.leafletLayer) {
    try {
      const pmtilesUrl = `/dados/regioes/${encodeURIComponent(regiaoId)}/mapa.pmtiles`;
      const resp = await fetch(pmtilesUrl, { method: 'HEAD' });
      if (resp.ok) {
        const pmLayer = window.protomapsL.leafletLayer({
          url: pmtilesUrl,
          theme: 'dark'
        });
        pmLayer.addTo(mapaInstancia);
      }
    } catch (e) {
      // Ignora se não houver pmtiles
    }
  }

  // 3. Malha viária vetorial offline (garante visualização das ruas mesmo sem internet)
  carregarMalhaViariaOffline(mapaInstancia, regiaoId);
}

async function carregarMalhaViariaOffline(mapaInstancia, regiaoId = 'lago-sul') {
  try {
    if (!_malhaViariaCache || _malhaViariaRegiao !== regiaoId) {
      const res = await fetch(`/api/mapa/${encodeURIComponent(regiaoId)}/vias`);
      if (res.ok) {
        _malhaViariaCache = await res.json();
        _malhaViariaRegiao = regiaoId;
      }
    }

    if (!_malhaViariaCache || !_malhaViariaCache.vias) return;

    const grupoVias = L.layerGroup();
    const vias = _malhaViariaCache.vias;

    vias.forEach(v => {
      const tipo = v.tipo || 'residential';
      const isPrincipal = ['motorway', 'trunk', 'primary', 'secondary'].includes(tipo);

      const poly = L.polyline(v.coords, {
        color: isPrincipal ? '#78909c' : '#37474f',
        weight: isPrincipal ? 3 : 1.8,
        opacity: isPrincipal ? 0.9 : 0.75,
        interactive: false
      }).addTo(grupoVias);

      if (v.nome && v.nome.includes('SHIS QI 23 Conjunto 8') && v.coords && v.coords.length >= 2) {
        const midIdx = Math.floor(v.coords.length / 2);
        const pMid = v.coords[midIdx];
        L.marker(pMid, {
          interactive: false,
          icon: L.divIcon({
            className: 'via-label-corrigida',
            html: `<div style="background: rgba(18,20,24,0.88); color: #ffd54f; font-size: 10px; font-weight: 800; padding: 1px 5px; border-radius: 4px; border: 1px solid rgba(255,213,79,0.5); white-space: nowrap; pointer-events: none;">SHIS QI 23 Conj. 8</div>`,
            iconSize: [110, 18],
            iconAnchor: [55, 9]
          })
        }).addTo(grupoVias);
      }
    });

    grupoVias.addTo(mapaInstancia);
  } catch (err) {
    console.warn('Malha viária offline não carregada:', err);
  }
}

function criarIconeMarcador(numero, tipo, status, isAtual, isSuspeito) {
  let cor = '#2196f3'; // casa padrão
  if (tipo === 'comercio') cor = '#ff9800'; // laranja comércio
  if (status === 'parcial') cor = '#ffb300'; // âmbar para entrega parcial (ainda há pacotes pendentes)
  if (isSuspeito) cor = '#f44336'; // vermelho para suspeito / rota errada
  if (status === 'concluida') cor = '#78909c'; // cinza concluída

  const tamanho = isAtual ? 36 : 28;
  const borda = isAtual ? '3px solid #ffffff' : (isSuspeito ? '2px solid #ffeb3b' : '2px solid rgba(0,0,0,0.5)');
  const sombra = isAtual ? 'box-shadow: 0 0 12px #ee4d2d;' : (isSuspeito ? 'box-shadow: 0 0 8px #f44336;' : '');

  const html = `
    <div style="
      background-color: ${cor};
      color: #fff;
      width: ${tamanho}px;
      height: ${tamanho}px;
      border-radius: 50%;
      display: flex;
      align-items: center;
      justify-content: center;
      font-weight: 800;
      font-size: ${isAtual ? 15 : 12}px;
      border: ${borda};
      ${sombra}
      cursor: pointer;
    ">
      ${isSuspeito ? '⚠️' : (status === 'concluida' ? '✓' : numero)}
    </div>
  `;

  return L.divIcon({
    html: html,
    className: 'custom-div-icon',
    iconSize: [tamanho, tamanho],
    iconAnchor: [tamanho / 2, tamanho / 2]
  });
}

function criarIconeBase(nome) {
  const html = `
    <div style="
      background-color: #304ffe;
      color: #fff;
      width: 34px;
      height: 34px;
      border-radius: 50%;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 17px;
      border: 3px solid #ffffff;
      box-shadow: 0 0 12px rgba(48, 79, 254, 0.9);
      cursor: pointer;
    " title="${_escaparMapaHtml(nome || 'Base de Saída')}">
      🏠
    </div>
  `;
  return L.divIcon({
    html: html,
    className: 'custom-div-icon',
    iconSize: [34, 34],
    iconAnchor: [17, 17]
  });
}

// =========================================================================
// MAPA DA ROTA (EM_ROTA)
// =========================================================================

let _enquadramentoInicialFeito = false;
let _usuarioInteragiuComMapa = false;
let _gpsCentralizadoPrimeiraVez = false;
let _marcadorAjustePino = null;
let _handlerCliqueAjustePino = null;

function resetarEstadoVisualizacaoMapa() {
  _enquadramentoInicialFeito = false;
  _usuarioInteragiuComMapa = false;
  _gpsCentralizadoPrimeiraVez = false;
}

function iniciarModoAjustePinoMapa(parada, onCoordAtualizada) {
  if (!_mapaRota) inicializarMapaRota();
  if (!_mapaRota || !parada) return;

  encerrarModoAjustePinoMapa();
  _usuarioInteragiuComMapa = true;
  _mapaRota.invalidateSize();
  _mapaRota.setView([parada.lat, parada.lon], Math.max(_mapaRota.getZoom(), 17), { animate: true });

  const iconeAjuste = L.divIcon({
    className: 'custom-div-icon',
    html: `<div style="width: 38px; height: 38px; border-radius: 50%; background: #ee4d2d; color: #fff; border: 3px solid #fff; box-shadow: 0 0 16px rgba(238,77,45,0.95); display: flex; align-items: center; justify-content: center; font-size: 18px; cursor: grab;">📍</div>`,
    iconSize: [38, 38],
    iconAnchor: [19, 19]
  });

  _marcadorAjustePino = L.marker([parada.lat, parada.lon], {
    icon: iconeAjuste,
    draggable: true,
    zIndexOffset: 3000
  }).addTo(_mapaRota);

  _marcadorAjustePino.on('dragend', () => {
    const pos = _marcadorAjustePino.getLatLng();
    if (onCoordAtualizada) onCoordAtualizada(pos.lat, pos.lng);
  });

  _handlerCliqueAjustePino = (e) => {
    if (_marcadorAjustePino && e && e.latlng) {
      _marcadorAjustePino.setLatLng(e.latlng);
      if (onCoordAtualizada) onCoordAtualizada(e.latlng.lat, e.latlng.lng);
    }
  };
  _mapaRota.on('click', _handlerCliqueAjustePino);
}

function encerrarModoAjustePinoMapa() {
  if (_mapaRota && _handlerCliqueAjustePino) {
    _mapaRota.off('click', _handlerCliqueAjustePino);
    _handlerCliqueAjustePino = null;
  }
  if (_mapaRota && _marcadorAjustePino) {
    _mapaRota.removeLayer(_marcadorAjustePino);
    _marcadorAjustePino = null;
  }
}

function inicializarMapaRota() {
  if (_mapaRota) return;

  const el = document.getElementById('map-container');
  if (!el) return;

  _mapaRota = L.map('map-container', {
    zoomControl: false,
    attributionControl: false
  }).setView([-15.836, -47.870], 15);

  window._mapaRota = _mapaRota;

  // Detecta quando o usuário interage manualmente (arrasto, toque ou zoom)
  _mapaRota.on('movestart dragstart zoomstart', (e) => {
    if (e.originalEvent) {
      _usuarioInteragiuComMapa = true;
    }
  });

  const regiaoAtual = (window._estadoApp && window._estadoApp.rota && window._estadoApp.rota.regiao) || 'lago-sul';
  configurarCamadasBase(_mapaRota, regiaoAtual);

  _camadaMarcadoresRota = L.layerGroup().addTo(_mapaRota);
  _camadaLinhaRota = L.layerGroup().addTo(_mapaRota);

  _registrarListenersTamanhoMapa();
  if (typeof ResizeObserver !== 'undefined' && !_resizeObserverRota) {
    _resizeObserverRota = new ResizeObserver((entries) => {
      const entry = entries && entries[0];
      if (entry && entry.contentRect && (entry.contentRect.width <= 0 || entry.contentRect.height <= 0)) return;
      if (_mapaRota) garantirTamanhoMapa(_mapaRota);
    });
    _resizeObserverRota.observe(el);
  }
  garantirTamanhoMapa(_mapaRota);
}

function atualizarMapa(paradas, trajeto, proximaParadaId, posicaoAtual, pontoBase, forcarEnquadramento = false) {
  if (!_mapaRota) inicializarMapaRota();
  if (!_mapaRota) return;

  if (forcarEnquadramento || !_enquadramentoInicialFeito) {
    _mapaRota.invalidateSize({ pan: false });
    garantirTamanhoMapa(_mapaRota);
  }

  _camadaMarcadoresRota.clearLayers();
  _camadaLinhaRota.clearLayers();

  if (!paradas || paradas.length === 0) return;

  const boundsPoints = [];

  // Marcador da Base: apenas em modo de teste ou se não houver GPS
  const isModoTeste = Boolean(window._estadoApp && window._estadoApp.rota && window._estadoApp.rota.modo_teste);
  if (pontoBase && pontoBase.lat && pontoBase.lon && (isModoTeste || !posicaoAtual)) {
    const iconeBase = criarIconeBase(pontoBase.nome);
    const mBase = L.marker([pontoBase.lat, pontoBase.lon], { icon: iconeBase }).addTo(_camadaMarcadoresRota);
    mBase.bindPopup(`<b>🏠 ${_escaparMapaHtml(pontoBase.nome || 'Ponto de Partida')}</b>`);
    boundsPoints.push([pontoBase.lat, pontoBase.lon]);
  }

  paradas.forEach((p) => {
    // Paradas com insucesso saem do mapa de entregas ativas para não poluir a rota
    if (p.status === 'insucesso') return;

    const isAtual = p.id === proximaParadaId;
    const tipo = p.is_comercio ? 'comercio' : 'casa';
    const isSuspeito = Boolean(p.suspeito);
    const icone = criarIconeMarcador(p.ordem, tipo, p.status, isAtual, isSuspeito);
    const zOffset = isAtual ? 1000 : (p.status === 'concluida' ? -500 : 200);

    const m = L.marker([p.lat, p.lon], { icon: icone, zIndexOffset: zOffset }).addTo(_camadaMarcadoresRota);
    m.on('click', () => {
      if (window.selecionarParadaManual) {
        window.selecionarParadaManual(p);
      }
    });

    boundsPoints.push([p.lat, p.lon]);
  });

  // Linha do trajeto real pelas ruas (seguindo o grafo viário do Lago Sul)
  const pontosLinha = (trajeto && trajeto.length > 1) ? trajeto : boundsPoints;
  if (pontosLinha.length > 1) {
    L.polyline(pontosLinha, {
      color: '#ee4d2d',
      weight: 4,
      opacity: 0.9,
      dashArray: '6, 6'
    }).addTo(_camadaLinhaRota);
  }

  // Marcador do GPS do Entregador (em markerPane com zIndexOffset alto para nunca ficar escondido atrás de paradas cinzas)
  if (posicaoAtual) {
    if (_marcadorGpsRota) {
      _marcadorGpsRota.setLatLng([posicaoAtual.lat, posicaoAtual.lon]);
      if (!_mapaRota.hasLayer(_marcadorGpsRota)) {
        _marcadorGpsRota.addTo(_mapaRota);
      }
    } else {
      const iconeGps = L.divIcon({
        className: 'gps-user-icon',
        html: `<div style="width: 20px; height: 20px; border-radius: 50%; background: #00e5ff; border: 3px solid #ffffff; box-shadow: 0 0 10px rgba(0, 229, 255, 0.95), 0 0 3px rgba(0,0,0,0.8);"></div>`,
        iconSize: [20, 20],
        iconAnchor: [10, 10]
      });
      _marcadorGpsRota = L.marker([posicaoAtual.lat, posicaoAtual.lon], {
        icon: iconeGps,
        zIndexOffset: 2000,
        interactive: false
      }).addTo(_mapaRota);
    }
  }

  // CONTROLE DE ENQUADRAMENTO E ZOOM:
  // Nunca reseta o zoom enquanto o usuário navega ou a cada atualização periódica de GPS/polling!
  if (!_enquadramentoInicialFeito || forcarEnquadramento) {
    if (posicaoAtual) {
      // Começa centralizado no GPS com zoom de rua, respeitando o espaço dos botões flutuantes no topo e do card inferior
      if (proximaParadaId) {
        const prox = paradas.find(p => p.id === proximaParadaId);
        if (prox) {
          const boundsPerto = L.latLngBounds([
            [posicaoAtual.lat, posicaoAtual.lon],
            [prox.lat, prox.lon]
          ]);
          _mapaRota.fitBounds(boundsPerto, {
            paddingTopLeft: [45, 115],
            paddingBottomRight: [45, 240],
            maxZoom: 16
          });
        } else {
          _mapaRota.setView([posicaoAtual.lat, posicaoAtual.lon], 16);
        }
      } else {
        _mapaRota.setView([posicaoAtual.lat, posicaoAtual.lon], 16);
      }
      _enquadramentoInicialFeito = true;
    } else if (boundsPoints.length > 0) {
      const bounds = L.latLngBounds(boundsPoints);
      _mapaRota.fitBounds(bounds, {
        paddingTopLeft: [40, 100],
        paddingBottomRight: [40, 220],
        maxZoom: 16
      });
      _enquadramentoInicialFeito = true;
    }
  } else if (!_usuarioInteragiuComMapa && posicaoAtual && !_gpsCentralizadoPrimeiraVez) {
    // Se o sinal do GPS chegou após o carregamento inicial e o usuário ainda não mexeu no mapa:
    _gpsCentralizadoPrimeiraVez = true;
    _mapaRota.setView([posicaoAtual.lat, posicaoAtual.lon], 16, { animate: true });
  }
}

// =========================================================================
// MAPA DE PREPARAÇÃO (PREPARACAO)
// =========================================================================

function inicializarMapaPrep() {
  if (_mapaPrep) return;

  const el = document.getElementById('prep-map-container');
  if (!el) return;

  _mapaPrep = L.map('prep-map-container', {
    zoomControl: false,
    attributionControl: false
  }).setView([-15.836, -47.870], 13);

  window._mapaPrep = _mapaPrep;

  const regiaoAtual = (window._estadoApp && window._estadoApp.rota && window._estadoApp.rota.regiao) || 'lago-sul';
  configurarCamadasBase(_mapaPrep, regiaoAtual);

  _camadaMarcadoresPrep = L.layerGroup().addTo(_mapaPrep);
  _camadaLinhaPrep = L.layerGroup().addTo(_mapaPrep);

  _registrarListenersTamanhoMapa();
  if (typeof ResizeObserver !== 'undefined' && !_resizeObserverPrep) {
    _resizeObserverPrep = new ResizeObserver((entries) => {
      const entry = entries && entries[0];
      if (entry && entry.contentRect && (entry.contentRect.width <= 0 || entry.contentRect.height <= 0)) return;
      if (_mapaPrep) garantirTamanhoMapa(_mapaPrep);
    });
    _resizeObserverPrep.observe(el);
  }
  garantirTamanhoMapa(_mapaPrep);
}

function atualizarMapaPrep(paradas, trajeto, pontoBase) {
  const el = document.getElementById('prep-map-container');
  if (!el || el.offsetParent === null) return;

  if (!_mapaPrep) inicializarMapaPrep();
  if (!_mapaPrep) return;

  _mapaPrep.invalidateSize({ pan: false });
  garantirTamanhoMapa(_mapaPrep);

  _camadaMarcadoresPrep.clearLayers();
  _camadaLinhaPrep.clearLayers();

  if (!paradas || paradas.length === 0) return;

  const boundsPoints = [];

  // Marcador da Base de Saída
  if (pontoBase && pontoBase.lat && pontoBase.lon) {
    const iconeBase = criarIconeBase(pontoBase.nome);
    const mBase = L.marker([pontoBase.lat, pontoBase.lon], { icon: iconeBase }).addTo(_camadaMarcadoresPrep);
    mBase.bindPopup(`<b>🏠 ${_escaparMapaHtml(pontoBase.nome || 'Base de Saída')}</b><br><span style="font-size:12px;color:#aaa;">Ponto de Partida Oficial</span>`);
    boundsPoints.push([pontoBase.lat, pontoBase.lon]);
  }

  paradas.forEach((p) => {
    const tipo = p.is_comercio ? 'comercio' : 'casa';
    const isSuspeito = Boolean(p.suspeito);
    const icone = criarIconeMarcador(p.ordem, tipo, p.status, false, isSuspeito);

    L.marker([p.lat, p.lon], { icon: icone }).addTo(_camadaMarcadoresPrep);
    boundsPoints.push([p.lat, p.lon]);
  });

  // Linha do trajeto real pelas ruas (seguindo o grafo viário do Lago Sul)
  const pontosLinha = (trajeto && trajeto.length > 1) ? trajeto : boundsPoints;
  if (pontosLinha.length > 1) {
    L.polyline(pontosLinha, {
      color: '#ee4d2d',
      weight: 3.5,
      opacity: 0.85,
      dashArray: '5, 5'
    }).addTo(_camadaLinhaPrep);

    const bounds = L.latLngBounds(boundsPoints.length > 0 ? boundsPoints : pontosLinha);
    _mapaPrep.fitBounds(bounds, { padding: [25, 25] });
  }
}

function centralizarNoGps(posicao) {
  if (_mapaRota && posicao) {
    _usuarioInteragiuComMapa = false;
    _mapaRota.setView([posicao.lat, posicao.lon], 16, { animate: true });
  }
}

function ajustarEnquadramentoGeral(paradas) {
  if (!_mapaRota || !paradas || paradas.length === 0) return;
  const bounds = L.latLngBounds(paradas.map(p => [p.lat, p.lon]));
  _mapaRota.fitBounds(bounds, { padding: [40, 40] });
}
