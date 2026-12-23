'use strict';
const frame = document.querySelector('iframe');
const status = document.querySelector('#status');
const origin = location.origin;
const maxBuffer = 32 * 1024 * 1024;
let transferStarted = false;
let stopped = false;
let ping, handshakeLimit, watch;
const abort = new AbortController();

function stopHandshake() {
  clearInterval(ping);
  clearTimeout(handshakeLimit);
  window.removeEventListener('message', ready);
}

function stop() {
  if (stopped) return false;
  stopped = true;
  stopHandshake();
  clearInterval(watch);
  abort.abort();
  return true;
}

function fail(message) {
  if (!stop()) return;
  frame.hidden = true;
  frame.remove();
  status.hidden = false;
  status.textContent = message + ' Close this view to use the timeline or save the original trace.';
  // Closing this one-use input also interrupts the native producer.
  void fetch('/cancel', {method: 'POST', cache: 'no-store'}).catch(() => {});
}

// Test transfer support before claiming the one-use response.
function supportedStream() {
  const channel = new MessageChannel();
  try {
    const stream = new ReadableStream({start(controller) { controller.close(); }});
    channel.port1.postMessage(stream, [stream]);
    return true;
  } catch { return false; }
  finally { channel.port1.close(); channel.port2.close(); }
}

async function readBounded(body) {
  const reader = body.getReader();
  const chunks = [];
  let bytes = 0;
  try {
    for (;;) {
      const item = await reader.read();
      if (item.done) break;
      bytes += item.value.byteLength;
      if (bytes > maxBuffer) throw new Error('This WebView requires stream transfer for traces above 32 MiB.');
      chunks.push(item.value);
    }
    if (!bytes) throw new Error('The trace is empty.');
    const result = new Uint8Array(bytes);
    let offset = 0;
    for (const chunk of chunks) { result.set(chunk, offset); offset += chunk.byteLength; }
    return result.buffer;
  } finally { await reader.cancel().catch(() => {}); }
}

function ready(event) {
  if (stopped || transferStarted || event.origin !== origin || event.source !== frame.contentWindow || event.data !== 'PONG') return;
  transferStarted = true;
  stopHandshake();
  void transfer();
}

async function transfer() {
  try {
    const streamSupported = supportedStream();
    const response = await fetch('/input', {cache: 'no-store', credentials: 'omit', signal: abort.signal});
    if (stopped) return;
    if (!response.ok || !response.body) throw new Error('The recording is unavailable or could not be read.');
    const meta = {title: 'trollm recording', localOnly: true, shareable: false};
    if (streamSupported) {
      const stream = response.body;
      frame.contentWindow.postMessage({perfetto: {...meta, stream}}, origin, [stream]);
    } else {
      const buffer = await readBounded(response.body);
      if (stopped) return;
      frame.contentWindow.postMessage({perfetto: {...meta, buffer}}, origin, [buffer]);
    }
    status.hidden = true;
    frame.hidden = false;
  } catch (error) { fail(error instanceof Error ? error.message : 'The recording could not be opened.'); }
}

window.addEventListener('message', ready);
if (location.hash === '#canvas2d') frame.dataset.renderer = 'canvas2d';
frame.src = '/perfetto/#!/?mode=embedded';
ping = setInterval(() => frame.contentWindow.postMessage('PING', origin), 200);
handshakeLimit = setTimeout(() => fail('Perfetto did not respond.'), 60000);
// The pinned viewer reports loader/engine failure inside this same-origin frame.
watch = setInterval(() => {
  try {
    const doc = frame.contentDocument;
    const overlay = doc?.getElementById('app_load_failure');
    const detail = doc?.getElementById('app_load_failure_err');
    // The pinned loader's full-size overlay exists with opacity:0 during
    // normal startup. Its error handler sets inline opacity:1 and a message.
    if (overlay?.style.opacity === '1' || detail?.textContent?.trim()) {
      fail('Perfetto could not load.');
    }
  } catch { fail('The viewer closed unexpectedly.'); }
}, 1000);
window.addEventListener('pagehide', stop);
