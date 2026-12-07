import { CONFIG } from './config.js';

async function initApp() {

    // Connect button logic
    const connectButton = document.getElementById('connectButton');
    const disconnectButton = document.getElementById('disconnectButton');
    const connectionDialog = document.getElementById('connectionDialog');
    const connectionForm = document.getElementById('connectionForm');
    const connectionSummary = document.getElementById('connectionSummary');
    const cancelConnectionButton = document.getElementById('cancelConnectionButton');
    const ipInput = document.getElementById('ipInput');
    const authKeyInput = document.getElementById('authKeyInput');
    const connectionSubmitButton = document.getElementById('connectionSubmitButton');
    const robotcamStatus = document.getElementById('robotcamStatus');
    let isConnected = false;
    let isConnecting = false;
    let connectionTarget = ipInput?.value || "127.0.0.1";

    function openConnectionDialog() {
        connectionDialog.hidden = false;
        ipInput.focus();
        ipInput.select();
    }

    function closeConnectionDialog() {
        connectionDialog.hidden = true;
    }

    function setDisconnectedUi() {
        isConnecting = false;
        connectButton.hidden = false;
        connectButton.disabled = false;
        connectButton.innerText = "Connect";
        disconnectButton.hidden = true;
        disconnectButton.disabled = false;
        connectionSummary.hidden = true;
        connectionSummary.innerText = "";
        robotcamStatus.hidden = false;
        robotcamStatus.innerText = "Not connected";
        if (CONFIG.robotCameraManager.resetFrame) CONFIG.robotCameraManager.resetFrame();
        connectionSubmitButton.disabled = false;
        connectionSubmitButton.innerText = "Connect";
    }

    function setConnectingUi(target) {
        connectButton.hidden = true;
        connectionSummary.hidden = false;
        connectionSummary.innerText = `Connecting to ${target}...`;
        disconnectButton.hidden = false;
        disconnectButton.disabled = false;
        disconnectButton.innerText = "Disconnect";
        robotcamStatus.hidden = true;
        connectionSubmitButton.disabled = true;
        connectionSubmitButton.innerText = "Connecting...";
    }

    function setConnectedUi(target) {
        isConnecting = false;
        connectButton.hidden = true;
        connectionSummary.hidden = false;
        connectionSummary.innerText = `Connected to ${target}`;
        disconnectButton.hidden = false;
        disconnectButton.disabled = false;
        disconnectButton.innerText = "Disconnect";
        robotcamStatus.hidden = true;
        connectionSubmitButton.disabled = false;
        connectionSubmitButton.innerText = "Connect";
    }

    function setDisconnectingUi() {
        disconnectButton.disabled = true;
        disconnectButton.innerText = "Disconnecting...";
    }

    function parseFurhatAddress(address) {
        const trimmedAddress = address.trim();
        if (!trimmedAddress) return "127.0.0.1";

        try {
            const urlString = /^[a-z][a-z0-9+.-]*:\/\//i.test(trimmedAddress)
                ? trimmedAddress
                : `http://${trimmedAddress}`;
            return new URL(urlString).hostname || trimmedAddress;
        } catch (error) {
            return trimmedAddress.split('/')[0].split(':')[0] || "127.0.0.1";
        }
    }

    function beginConnection() {
        if (isConnecting || isConnected) return;
        isConnecting = true;
        connectionTarget = parseFurhatAddress(ipInput.value);
        ipInput.value = connectionTarget;
        closeConnectionDialog();
        setConnectingUi(connectionTarget);
        try {
            CONFIG.eventBus.connect();
        } catch (error) {
            console.error('Unable to start connection:', error);
            setDisconnectedUi();
            openConnectionDialog();
        }
    }

    // Set up connection state handlers
    CONFIG.eventBus.on('connection.success', () => {
        isConnected = true;
        closeConnectionDialog();
        setConnectedUi(connectionTarget);
        waitForConnection();
    });

    CONFIG.eventBus.on('connection.error', () => {
        isConnected = false;
        setDisconnectedUi();
        openConnectionDialog();
    });

    CONFIG.eventBus.on('connection.closed', (data) => {
        isConnected = false;
        setDisconnectedUi();
        // Cleanup managers when disconnected
        if (CONFIG.sendAudioManager.cleanup) CONFIG.sendAudioManager.cleanup();
        if (CONFIG.receiveAudioManager.cleanup) CONFIG.receiveAudioManager.cleanup();
        if (CONFIG.mediaPipeManager.disableTracking) CONFIG.mediaPipeManager.disableTracking();
        // Reset checkboxes
        webcamCheckbox.checked = false;
        sendAudioCheckbox.checked = false;
        receiveAudioCheckbox.checked = false;
        attendClosestCheckbox.checked = false;
    });

    connectButton.addEventListener('click', () => {
        openConnectionDialog();
    });

    disconnectButton.addEventListener('click', () => {
        CONFIG.eventBus.disconnect();
        setDisconnectingUi();
    });

    connectionForm.addEventListener('submit', (event) => {
        event.preventDefault();
        beginConnection();
    });

    connectionSubmitButton.addEventListener('click', (event) => {
        event.preventDefault();
        beginConnection();
    });

    connectionSubmitButton.addEventListener('pointerdown', (event) => {
        event.preventDefault();
        beginConnection();
    });

    connectionSubmitButton.addEventListener('mousedown', (event) => {
        event.preventDefault();
        beginConnection();
    });

    connectionSubmitButton.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            beginConnection();
        }
    });

    cancelConnectionButton.addEventListener('click', closeConnectionDialog);

    connectionDialog.addEventListener('click', (event) => {
        if (event.target === connectionSubmitButton) {
            beginConnection();
            return;
        }
    });

    connectionDialog.addEventListener('pointerup', (event) => {
        if (event.target === connectionSubmitButton) {
            beginConnection();
        }
    });

    window.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && !connectionDialog.hidden) {
            closeConnectionDialog();
        }
    });

    // Checkbox logic
    const webcamCheckbox = document.getElementById('webcamCheckbox');
    const sendAudioCheckbox = document.getElementById('sendAudioCheckbox');
    const receiveAudioCheckbox = document.getElementById('receiveAudioCheckbox');
    const attendClosestCheckbox = document.getElementById('attendClosestCheckbox');
    const cameraSelect = document.getElementById('cameraSelect');
    const microphoneSelect = document.getElementById('microphoneSelect');

    // Store reference to checkbox in CONFIG for access from other modules
    CONFIG.attendClosestCheckbox = attendClosestCheckbox;

    async function populateDeviceSelect(selectElement, devices, defaultLabel) {
        if (!selectElement) return;

        const selectedDeviceId = selectElement.value;
        selectElement.innerHTML = '';

        const defaultOption = document.createElement('option');
        defaultOption.value = '';
        defaultOption.textContent = defaultLabel;
        selectElement.appendChild(defaultOption);

        devices.forEach((device, index) => {
            const option = document.createElement('option');
            option.value = device.deviceId;
            option.textContent = device.label || `${defaultLabel} ${index + 1}`;
            selectElement.appendChild(option);
        });

        if ([...selectElement.options].some(option => option.value === selectedDeviceId)) {
            selectElement.value = selectedDeviceId;
        }
    }

    async function refreshMediaDevices() {
        if (!navigator.mediaDevices?.enumerateDevices) return;

        try {
            const devices = await navigator.mediaDevices.enumerateDevices();
            await populateDeviceSelect(
                cameraSelect,
                devices.filter(device => device.kind === 'videoinput'),
                'Default camera'
            );
            await populateDeviceSelect(
                microphoneSelect,
                devices.filter(device => device.kind === 'audioinput'),
                'Default microphone'
            );
        } catch (error) {
            console.warn('Unable to enumerate media devices:', error);
        }
    }

    if (cameraSelect) {
        cameraSelect.addEventListener('change', async () => {
            try {
                await CONFIG.mediaPipeManager.setVideoDevice(cameraSelect.value);
            } catch (error) {
                console.error('Unable to switch camera:', error);
            }
            await refreshMediaDevices();
        });
    }

    if (microphoneSelect) {
        microphoneSelect.addEventListener('change', async () => {
            try {
                await CONFIG.sendAudioManager.setAudioDevice(microphoneSelect.value);
            } catch (error) {
                console.error('Unable to switch microphone:', error);
            }
            await refreshMediaDevices();
        });
    }

    await refreshMediaDevices();
    navigator.mediaDevices?.addEventListener?.('devicechange', refreshMediaDevices);

    if (webcamCheckbox) {
        webcamCheckbox.addEventListener('change', async () => {
            try {
                if (webcamCheckbox.checked) {
                    await CONFIG.mediaPipeManager.enableTracking();
                } else {
                    CONFIG.mediaPipeManager.disableTracking();
                }
            } catch (error) {
                console.error('Unable to start face tracking:', error);
                webcamCheckbox.checked = false;
            }
            await refreshMediaDevices();
        });
    }
    if (sendAudioCheckbox) {
        sendAudioCheckbox.addEventListener('change', async () => {
            try {
                await CONFIG.sendAudioManager.toggleSendAudio(sendAudioCheckbox.checked);
            } catch (error) {
                console.error('Unable to start audio capture:', error);
                sendAudioCheckbox.checked = false;
            }
            await refreshMediaDevices();
        });
    }
    if (receiveAudioCheckbox) {
        receiveAudioCheckbox.addEventListener('change', async () => {
            try {
                await CONFIG.receiveAudioManager.toggleReceiveAudio(receiveAudioCheckbox.checked);
            } catch (error) {
                console.error('Unable to start robot microphone playback:', error);
                receiveAudioCheckbox.checked = false;
            }
        });
    }

    if (attendClosestCheckbox) {
        attendClosestCheckbox.addEventListener('change', () => {
            CONFIG.robotCameraManager.setAttendClosest(attendClosestCheckbox.checked);
        });
    }

    function waitForConnection() {
        if (CONFIG.eventBus.isConnected()) {
            CONFIG.robotCameraManager.init();
            CONFIG.sendAudioManager.init();
            CONFIG.receiveAudioManager.init();
            CONFIG.mediaPipeManager.init();
        } else {
            setTimeout(waitForConnection, 200); 
        }
    }
}

if (document.readyState === 'loading') {
    window.addEventListener('DOMContentLoaded', initApp, { once: true });
} else {
    initApp();
}
