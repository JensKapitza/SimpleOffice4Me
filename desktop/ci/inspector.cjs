'use strict';

// Minimal Node 24 Inspector transport; no browser/test framework dependency.
class Inspector {
  constructor(socket) {
    this.socket = socket;
    this.sequence = 0;
    this.pending = new Map();
    this.events = [];
    this.listeners = new Map();
    this.disconnected = false;
    socket.addEventListener('message', ({data}) => {
      if (this.disconnected) return;
      const message = JSON.parse(String(data));
      if (message.id) {
        const request = this.pending.get(message.id);
        if (!request) return;
        this.pending.delete(message.id);
        clearTimeout(request.timer);
        if (message.error) request.reject(new Error(JSON.stringify(message.error)));
        else request.resolve(message.result);
      } else {
        this.events.push(message);
        for (const listener of this.listeners.keys()) listener(message);
      }
    });
    socket.addEventListener('close', () => this.disconnect());
    socket.addEventListener('error', () => {
      if (this.disconnected) return;
      this.disconnect(new Error('Inspector transport error'));
      socket.close();
    });
  }

  disconnect(error = new Error('Inspector disconnected')) {
    if (this.disconnected) return;
    this.disconnected = true;
    for (const request of this.pending.values()) {
      clearTimeout(request.timer);
      request.reject(error);
    }
    this.pending.clear();
    for (const cancel of this.listeners.values()) cancel(error);
    this.listeners.clear();
    this.events.length = 0;
  }

  static async connect(url, timeout = 10000) {
    const socket = new WebSocket(url);
    await new Promise((resolve, reject) => {
      const finish = error => {
        clearTimeout(timer);
        socket.removeEventListener('open', onOpen);
        socket.removeEventListener('error', onError);
        socket.removeEventListener('close', onClose);
        if (error) reject(error);
        else resolve();
      };
      const onOpen = () => finish();
      const onError = () => finish(new Error('Inspector connection failed'));
      const onClose = () => finish(new Error('Inspector disconnected before connection'));
      const timer = setTimeout(() => {
        finish(new Error('Inspector connection timeout'));
        socket.close();
      }, timeout);
      socket.addEventListener('open', onOpen);
      socket.addEventListener('error', onError);
      socket.addEventListener('close', onClose);
    });
    return new Inspector(socket);
  }

  send(method, params = {}, timeout = 10000) {
    if (this.disconnected) return Promise.reject(new Error('Inspector disconnected'));
    return new Promise((resolve, reject) => {
      const id = ++this.sequence;
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`Inspector timeout: ${method}`));
      }, timeout);
      this.pending.set(id, {resolve, reject, timer});
      try {
        this.socket.send(JSON.stringify({id, method, params}));
      } catch (error) {
        clearTimeout(timer);
        this.pending.delete(id);
        reject(error);
      }
    });
  }

  async waitFor(method, timeout = 10000) {
    if (this.disconnected) throw new Error('Inspector disconnected');
    const take = () => {
      const index = this.events.findIndex((event) => event.method === method);
      return index < 0 ? null : this.events.splice(index, 1)[0].params;
    };
    const existing = take();
    if (existing) return existing;
    return new Promise((resolve, reject) => {
      const listener = () => {
        const event = take();
        if (!event) return;
        clearTimeout(timer);
        this.listeners.delete(listener);
        resolve(event);
      };
      const cancel = error => {
        clearTimeout(timer);
        this.listeners.delete(listener);
        reject(error);
      };
      const timer = setTimeout(() => cancel(new Error(`Inspector event timeout: ${method}`)), timeout);
      this.listeners.set(listener, cancel);
    });
  }

  async evaluate(expression, callFrameId, timeout) {
    const result = await this.send(callFrameId ? 'Debugger.evaluateOnCallFrame' : 'Runtime.evaluate', {
      expression, returnByValue: true, ...(callFrameId ? {callFrameId} : {awaitPromise: true})
    }, timeout);
    if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
    return result.result.value;
  }

  close() {
    if (this.disconnected) return;
    this.disconnect();
    this.socket.close();
  }
}

module.exports = {Inspector};
