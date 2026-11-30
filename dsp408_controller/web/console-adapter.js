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
  let socket, ready, binding, changing = false;
  const versions = new Map();
  const changes = new BroadcastChannel("dsp408-connection");
  changes.onmessage = event => {
    if (binding && event.data !== binding.identity) location.reload();
  };
  function attach() {
    if (!ready) {
      const tab = crypto.randomUUID();
      const stream = new WebSocket("ws://" + location.host + "/host/tab/" + tab);
      socket = stream;
      ready = new Promise((resolve, reject) => {
        stream.onopen = () => resolve(tab);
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

  async function call(action, payload = {}, signal, scope = binding) {
    const tab = await attach();
    const response = await fetch("/host/" + action, { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...payload, tab, ...scope }), signal,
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

  async function describe() {
    const result = await call("describe");
    if (!binding) binding = { deviceId: result.deviceId, identity: result.identity };
    if (result.identity !== binding.identity) location.reload();
    return result;
  }

  async function connection(action, options) {
    if (changing) throw new Error("The device connection is changing.");
    changing = true;
    try {
      const result = await call(action, options);
      changes.postMessage(result.identity);
      return result;
    } catch (error) {
      changing = false;
      throw error;
    }
  }

  return {
    describe,
    listTargets: transport => call("targets", { transport }),
    listDevices: ({ signal } = {}) => call("devices", {}, signal),
    selectDevice: id => connection("select", { id }),
    readDeviceMeters: (id, { signal } = {}) => call("device-meters", { id }, signal),
    connect: target => connection("connect", target),
    disconnect: () => connection("disconnect"),
    quit: () => call("quit"),
    async request(operation, { method = "GET", query = {}, body = {}, signal, deviceId, identity } = {}) {
      if (changing || (deviceId !== undefined && deviceId !== binding?.deviceId) ||
          (identity !== undefined && identity !== binding?.identity)) {
        throw new Error("The device connection changed. Reload the console.");
      }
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
