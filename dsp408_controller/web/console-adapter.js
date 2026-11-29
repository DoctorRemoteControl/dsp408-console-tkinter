// Per-document identity prevents an old tab from addressing a newly selected DSP.
const writeReads = {
  gain: "status", mute: "status", delay: "status", phase: "status", name: "status",
  peq: "peq-json", crossover: "crossovers-json", route: "matrix-json", "matrix-gain": "matrix-json",
  gate: "gates-json", limiter: "limiters-json", "output-compressor": "output-compressors-json",
  "input-compressor": "input-compressors-json", "fir-generator": "fir-json", "fir-mode": "fir-mode-json",
  "test-tone-source": "test-tone", "test-tone-sine": "test-tone",
  "preset-recall": "presets-json", "preset-store": "presets-json",
};

function versionKey(operation, channel) {
  return ["peq-json", "fir-mode-json"].includes(operation) ? operation + "/" + channel :
    operation === "channel-status" ? "status" : operation;
}

let service;
export function createHost() {
  service ??= openService();
  return service;
}

function openService() {
  let socket, ready, tab, identity;
  const versions = new Map();
  const changes = new BroadcastChannel("dsp408-connection");
  changes.onmessage = event => {
    if (identity && event.data !== identity) location.reload();
  };
  function attach() {
    if (!ready) {
      tab = crypto.randomUUID();
      const stream = new WebSocket("ws://" + location.host + "/host/tab/" + tab);
      socket = stream;
      ready = new Promise((resolve, reject) => {
        stream.onopen = resolve;
        stream.onerror = () => reject(new Error("Local console connection failed"));
        stream.onclose = () => {
          reject(new Error("Local console connection closed"));
          if (stream === socket) ready = undefined;
        };
      });
    }
    return ready;
  }
  addEventListener("pagehide", () => { socket?.close(); ready = undefined; });
  addEventListener("pageshow", event => { if (event.persisted) void attach().catch(() => {}); });

  async function call(action, payload = {}, signal) {
    await attach();
    const response = await fetch("/host/" + action, { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...payload, tab, identity }), signal,
    });
    const result = await response.json();
    if (!response.ok) {
      const error = new Error(result.error || response.statusText);
      error.httpStatus = response.status;
      if (result.connection_changed) location.reload();
      throw error;
    }
    return result;
  }

  async function connection(action, options) {
    const result = await call(action, options);
    if (identity !== result.identity) versions.clear();
    identity = result.identity;
    if (action !== "describe") changes.postMessage(identity);
    return result;
  }

  return {
    describe: () => connection("describe"),
    listTargets: transport => call("targets", { transport }),
    connect: target => connection("connect", target),
    disconnect: () => connection("disconnect"),
    quit: () => call("quit"),
    async request(operation, { method = "GET", query = {}, body = {}, signal } = {}) {
      const source = method === "POST" ? writeReads[operation] : operation;
      const key = versionKey(source, query.channel || body.channel);
      if (method === "POST" && source && body.settings_version === undefined) {
        body = { ...body, settings_version: versions.get(key) };
      }
      const result = await call("request", { operation, method, query, body }, signal);
      if (source && result.settings_version) versions.set(key, result.settings_version);
      return result;
    },
  };
}
