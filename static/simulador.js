/**
 * Módulo simulador.js: controle do piloto automático e aceleração do relógio no Modo de Teste.
 */

let _pilotoAtivo = false;
let _intervaloPiloto = null;

async function ajustarVelocidadeRelogio(fator) {
  try {
    const res = await fetch('/api/teste/relogio', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ fator: parseFloat(fator) })
    });
    return await res.json();
  } catch (e) {
    console.error('Erro ao ajustar relógio simulado:', e);
  }
}

async function atualizarPosicaoSimulada(lat, lon) {
  try {
    const res = await fetch('/api/teste/posicao', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ lat: lat, lon: lon })
    });
    return await res.json();
  } catch (e) {
    console.error('Erro ao atualizar posição simulada:', e);
  }
}

function iniciarPilotoAutomatico(obterProximaParada, concluirParadaCallback) {
  if (_pilotoAtivo) return;
  _pilotoAtivo = true;

  // A cada 2 segundos no relógio real, conclui uma parada
  _intervaloPiloto = setInterval(async () => {
    const prox = obterProximaParada();
    if (!prox) {
      pararPilotoAutomatico();
      return;
    }
    // Teleporta a posição para a parada
    await atualizarPosicaoSimulada(prox.lat, prox.lon);
    // Conclui a parada
    await concluirParadaCallback(prox.id);
  }, 2000);
}

function pararPilotoAutomatico() {
  _pilotoAtivo = false;
  if (_intervaloPiloto) {
    clearInterval(_intervaloPiloto);
    _intervaloPiloto = null;
  }
}

function isPilotoAtivo() {
  return _pilotoAtivo;
}
