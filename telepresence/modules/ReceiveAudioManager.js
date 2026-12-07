import { CONFIG, getWebSocketUrl } from '../config.js';

export class ReceiveAudioManager {
    constructor() {
        this.receiveWorkletNode = null;
        this.receiveAudioContext = null;
        this.receivingAudio = false;
        this.pendingAudio = [];
        this.syncTimer = null;
        this.lastCorrectionTime = 0;
        this.handlersInitialized = false;
    }

    async startReceiveAudio() {
        try {
            CONFIG.eventBus.send("request.audio.start");

            this.receiveAudioContext = new AudioContext({ sampleRate: 16000 });
            await this.receiveAudioContext.audioWorklet.addModule('./modules/ReceiveAudioProcessor.js');

            this.receiveWorkletNode = new AudioWorkletNode(this.receiveAudioContext, "ReceiveAudioProcessor");
            this.receiveWorkletNode.connect(this.receiveAudioContext.destination);

            this.receivingAudio = true;
            this.pendingAudio = [];
        } catch (error) {
            console.error("Error starting audio receive:", error);
            this.stopReceiveAudio();
            throw error;
        }
    }

    audioReceived(event) {
        const base64Data = event && event.microphone;
        if (this.receiveWorkletNode && base64Data) {
            let data = Uint8Array.from(atob(base64Data), c => c.charCodeAt(0));
            const pcmData = new Int16Array(data.buffer);
            const floatData = Float32Array.from(pcmData, val => val / 32768);
            if (!CONFIG.state.userSpeaking) {
                this.enqueueAudio(floatData, event.timestamp);
            }
        }
    }

    enqueueAudio(floatData, timestamp) {
        const cameraTimestamp = CONFIG.state.latestCameraTimestamp;
        if (!Number.isFinite(timestamp) || !Number.isFinite(cameraTimestamp)) {
            this.postAudio(floatData);
            return;
        }

        const drift = timestamp - cameraTimestamp;
        const sync = CONFIG.audio.sync;
        if (drift < -sync.maxAudioLagSeconds) {
            this.correctLaggingAudio();
            return;
        }

        if (drift > sync.maxAudioLeadSeconds) {
            this.pendingAudio.push({
                data: floatData,
                timestamp,
                queuedAt: performance.now()
            });
            this.scheduleSyncFlush();
            return;
        }

        this.postAudio(floatData);
    }

    scheduleSyncFlush() {
        if (this.syncTimer) {
            return;
        }
        this.syncTimer = setTimeout(() => {
            this.syncTimer = null;
            this.flushPendingAudio();
        }, 25);
    }

    flushPendingAudio() {
        if (!this.receiveWorkletNode || this.pendingAudio.length === 0) {
            this.pendingAudio = [];
            return;
        }

        const cameraTimestamp = CONFIG.state.latestCameraTimestamp;
        const sync = CONFIG.audio.sync;
        const now = performance.now();
        const remaining = [];

        for (const packet of this.pendingAudio) {
            if (!Number.isFinite(cameraTimestamp)) {
                this.postAudio(packet.data);
                continue;
            }

            const drift = packet.timestamp - cameraTimestamp;
            const heldSeconds = (now - packet.queuedAt) / 1000;
            if (drift < -sync.maxAudioLagSeconds) {
                this.correctLaggingAudio();
            } else if (drift <= sync.maxAudioLeadSeconds || heldSeconds >= sync.maxHoldSeconds) {
                this.postAudio(packet.data);
            } else {
                remaining.push(packet);
            }
        }

        this.pendingAudio = remaining;
        if (this.pendingAudio.length > 0) {
            this.scheduleSyncFlush();
        }
    }

    correctLaggingAudio() {
        const now = performance.now();
        if (now - this.lastCorrectionTime < CONFIG.audio.sync.correctionCooldownMs) {
            return;
        }
        this.lastCorrectionTime = now;
        this.pendingAudio = [];
        if (this.receiveWorkletNode) {
            this.receiveWorkletNode.port.postMessage({ type: "clear" });
        }
    }

    postAudio(floatData) {
        this.receiveWorkletNode.port.postMessage({ type: "audio", data: floatData });
    }

    stopReceiveAudio() {
        CONFIG.eventBus.send("request.audio.stop");
        this.pendingAudio = [];
        if (this.syncTimer) {
            clearTimeout(this.syncTimer);
            this.syncTimer = null;
        }
        if (this.receiveWorkletNode) {
            this.receiveWorkletNode.disconnect();
            this.receiveWorkletNode = null;
        }
        if (this.receiveAudioContext) {
            this.receiveAudioContext.close();
            this.receiveAudioContext = null;
        }
        this.receivingAudio = false;
        //eventBus.emit('audioReceiveStopped');
    }

    async toggleReceiveAudio(enable) {
        if (enable) {
            await this.startReceiveAudio();
        } else {
            this.stopReceiveAudio();
        }
    }

    cleanup() {
        this.stopReceiveAudio();
    }

    init() {
        if (this.handlersInitialized) return;
        this.handlersInitialized = true;
        CONFIG.eventBus.on('response.audio.data', (event) => this.audioReceived(event));
    }
}
