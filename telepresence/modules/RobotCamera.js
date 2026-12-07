import { CONFIG, getWebSocketUrl } from '../config.js';

export class RobotCameraManager {
    constructor() {
        this.currentUsers = [];
        this.robotcamContainer = document.getElementById("robotcam_container");
        this.robotcam = document.getElementById("robotcam");
        this.robotcamOverlay = document.getElementById("robotcam_overlay");
        this.robotcamOverlayCtx = this.robotcamOverlay.getContext("2d");
        this.controls = document.getElementById("controls");
        this.handlersInitialized = false;
        this.cameraAspectRatio = 4 / 3;
    }

    resizeRobotcam() {
        const maxHeight = this.robotcamContainer.clientHeight || window.innerHeight;
        const maxWidth = this.robotcamContainer.clientWidth || Math.max(0, window.innerWidth - CONFIG.ux.controlWidth);
        const margin = 5;
        if (maxWidth <= margin || maxHeight <= margin) {
            return;
        }

        const camWidth = Math.floor(Math.min(maxWidth - margin, (maxHeight - margin) * this.cameraAspectRatio));
        const camHeight = Math.max(1, Math.floor(camWidth / this.cameraAspectRatio));
        this.robotcam.style.width = camWidth + "px";
        this.robotcam.style.height = camHeight + "px";

        this.robotcamOverlay.width = camWidth;
        this.robotcamOverlay.height = camHeight;
        
        this.robotcamOverlay.style.width = this.robotcam.style.width;
        this.robotcamOverlay.style.height = this.robotcam.style.height;
        
        this.robotcam.style.left = maxWidth / 2 - camWidth / 2 + "px";
        this.robotcam.style.top = maxHeight / 2 - camHeight / 2 + "px";
        this.robotcamOverlay.style.left = this.robotcam.style.left;
        this.robotcamOverlay.style.top = this.robotcam.style.top;

        this.robotcamOverlayCtx = this.robotcamOverlay.getContext("2d");
    }

    userRect(user) {
        if (!user || !user.face) {
            return { x: 0, y: 0, w: 0, h: 0 };
        }
        const { width, height } = this.robotcamOverlay;
        return {
            x: user.face.x * width,
            y: user.face.y * height,
            w: user.face.w * width,
            h: user.face.h * height,
        };
    }      

    drawUserIdLabel(user, rect, color) {
        if (!user.face || user.id === undefined || user.id === null) {
            return;
        }

        const ctx = this.robotcamOverlayCtx;
        const label = String(user.id);
        const paddingX = 8;
        const labelHeight = 24;
        const labelGap = 3;

        ctx.save();
        ctx.font = "700 14px Arial, sans-serif";
        ctx.textBaseline = "middle";

        const labelWidth = Math.ceil(ctx.measureText(label).width) + paddingX * 2;
        const maxX = Math.max(0, this.robotcamOverlay.width - labelWidth);
        const labelX = Math.min(Math.max(0, rect.x), maxX);
        const labelY = rect.y - labelHeight - labelGap >= 0
            ? rect.y - labelHeight - labelGap
            : Math.min(rect.y + labelGap, this.robotcamOverlay.height - labelHeight);

        ctx.fillStyle = color;
        ctx.fillRect(labelX, labelY, labelWidth, labelHeight);
        ctx.fillStyle = "#ffffff";
        ctx.fillText(label, labelX + paddingX, labelY + labelHeight / 2);
        ctx.restore();
    }
      
    drawUsers() {
        this.robotcamOverlayCtx.clearRect(0, 0, this.robotcamOverlay.width, this.robotcamOverlay.height);
        for (const user of this.currentUsers) {
            const rect = this.userRect(user);
            if (user.attended) {
                this.robotcamOverlayCtx.strokeStyle = 'purple';
            } else {
                this.robotcamOverlayCtx.strokeStyle = 'orange';
            }
            this.robotcamOverlayCtx.lineWidth = 4;
            this.robotcamOverlayCtx.strokeRect(rect.x, rect.y, rect.w, rect.h);
            this.drawUserIdLabel(user, rect, this.robotcamOverlayCtx.strokeStyle);
        }
    }      

    setAttendClosest(enabled) {
        if (enabled) {
            this.attendUser("closest")
        }
    }

    clearAttendClosestCheckbox() {
        if (CONFIG.attendClosestCheckbox) {
            CONFIG.attendClosestCheckbox.checked = false;
        }
    }

    updateUsers(users) {
        this.currentUsers = users;
        const closeUsers = users.filter(user => user.distance < 1.5);
        closeUsers.sort((a, b) => a.x - b.x);
        this.drawUsers();
    }

    attendUser(userId) {
        CONFIG.state.userHeadposeHist.reset(CONFIG.state.userHeadpose.yaw, CONFIG.state.userHeadpose.pitch, CONFIG.state.userHeadpose.roll);
        
        // Clear the attend closest checkbox when manually attending users
        if (userId !== "closest") {
            this.clearAttendClosestCheckbox();
        }
        
        if (userId == "nobody") {
            CONFIG.eventBus.send("request.attend.location", { x: 0, y: 0, z: 1 });
        } else {
            CONFIG.eventBus.send("request.attend.user", { user_id: userId });
        }
    }

    handleCameraFrame(data, timestamp) {
        if (Number.isFinite(timestamp)) {
            CONFIG.state.latestCameraTimestamp = timestamp;
        }
        const wasHidden = this.robotcam.hidden;
        const imageUrl = `data:image/jpeg;base64,${data}`;
        this.robotcam.src = imageUrl;
        this.robotcam.hidden = false;
        if (wasHidden) {
            this.resizeRobotcam();
            this.drawUsers();
        }
    }

    resetFrame() {
        this.currentUsers = [];
        CONFIG.state.latestCameraTimestamp = null;
        this.robotcam.removeAttribute("src");
        this.robotcam.hidden = true;
        this.robotcamOverlayCtx.clearRect(0, 0, this.robotcamOverlay.width, this.robotcamOverlay.height);
    }

    handleOverlayClick(event) {
        const rect = this.robotcamOverlay.getBoundingClientRect();
        const x = (event.clientX - rect.left) * (this.robotcamOverlay.width / rect.width);
        const y = (event.clientY - rect.top) * (this.robotcamOverlay.height / rect.height);

        for (const user of this.currentUsers) {
            const { x: userX, y: userY, w: userW, h: userH } = this.userRect(user);
            if (x > userX && x < userX + userW && y > userY && y < userY + userH) {
                this.attendUser(user.id);
                return;
            }
        }
        this.attendUser("nobody");
    }

    setupEventHandlers() {
        if (this.handlersInitialized) return;
        this.handlersInitialized = true;
        this.robotcamOverlay.addEventListener("click", (event) => this.handleOverlayClick(event));
        this.robotcam.addEventListener("load", () => {
            const { naturalWidth, naturalHeight } = this.robotcam;
            if (naturalHeight && naturalWidth / naturalHeight !== this.cameraAspectRatio) {
                this.cameraAspectRatio = naturalWidth / naturalHeight;
                this.resizeRobotcam();
                this.drawUsers();
            }
        });
        window.addEventListener('resize', () => {
            this.resizeRobotcam();
            this.drawUsers();
        });
        CONFIG.eventBus.on('response.users.data', (event) => this.updateUsers(event.users));
        CONFIG.eventBus.on('response.camera.data', (event) => this.handleCameraFrame(event.image, event.timestamp));
    }

    init() {
        this.setupEventHandlers();
        this.resizeRobotcam();
    }

}
