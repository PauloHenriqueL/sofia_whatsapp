/* Botão "Ativar notificações" do painel: o celular toca a cada mensagem nova.
 *
 * O botão só aparece se o servidor tem as notificações ligadas (a rota da
 * chave responde 404 desligada), o aparelho suporta e ainda não há inscrição.
 * O aviso em si é tratado no sw.js. No iPhone só funciona com o painel
 * instalado na tela de início.
 */
(function () {
  'use strict';

  var botao = document.querySelector('[data-notificar]');
  if (!botao) return;

  var ios = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  var instalado = navigator.standalone === true ||
    window.matchMedia('(display-mode: standalone)').matches;
  var AVISO_IOS = 'No iPhone, as notificações só funcionam com o painel instalado na tela de início. ' +
    'Toque em Compartilhar e em "Adicionar à Tela de Início", e abra o painel por lá.';

  function enviar(metodo, inscricao) {
    return fetch('/painel/notificacoes/inscricao', {
      method: metodo,
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(inscricao.toJSON()),
    });
  }

  function chaveParaBytes(base64url) {
    var base64 = (base64url + '='.repeat((4 - base64url.length % 4) % 4))
      .replace(/-/g, '+').replace(/_/g, '/');
    return Uint8Array.from(atob(base64), function (c) { return c.charCodeAt(0); });
  }

  async function ativar() {
    if (await Notification.requestPermission() !== 'granted') return;
    var chave = await (await fetch('/painel/notificacoes/chave', { credentials: 'same-origin' })).json();
    var registro = await navigator.serviceWorker.ready;
    var inscricao = await registro.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: chaveParaBytes(chave.chave),
    });
    await enviar('POST', inscricao);
    botao.hidden = true;
  }

  async function iniciar() {
    var chave = await fetch('/painel/notificacoes/chave', { credentials: 'same-origin' });
    if (!chave.ok) return;
    if (ios && !instalado) {
      botao.hidden = false;
      botao.addEventListener('click', function () { alert(AVISO_IOS); });
      return;
    }
    if (!('serviceWorker' in navigator && 'PushManager' in window) ||
        Notification.permission === 'denied') return;
    var registro = await navigator.serviceWorker.ready;
    var inscricao = await registro.pushManager.getSubscription();
    if (inscricao) {
      // Reenvia: cobre quem entrou com outro usuário neste aparelho.
      enviar('POST', inscricao);
      return;
    }
    botao.hidden = false;
    botao.addEventListener('click', function () { ativar().catch(function () {}); });
  }

  iniciar().catch(function () {});
})();
