(() => {
  const panel = document.querySelector('.posture-review-panel');
  if (!panel) return;

  const layout = document.getElementById('videoReviewLayout');
  const button = document.getElementById('postureReviewButton');
  const status = document.getElementById('postureReviewStatus');
  const cameraStage = document.getElementById('postureCameraStage');
  const cameraFrame = document.getElementById('postureCameraFrame');
  const cameraVideo = document.getElementById('postureCameraVideo');
  const cameraCanvas = document.getElementById('postureCameraCanvas');
  const stopButton = document.getElementById('postureCameraStop');
  const configSummary = document.getElementById('postureConfigSummary');
  const setupDialog = document.getElementById('postureSetupDialog');
  const setupContinue = document.getElementById('postureSetupContinue');
  const setupCancel = document.getElementById('postureSetupCancel');
  const setupClose = document.getElementById('postureSetupClose');
  const context = cameraCanvas?.getContext('2d');
  const csrfToken = panel.dataset.csrfToken;
  const loginUrl = panel.dataset.loginUrl;
  const wasmUrl = new URL('../vendor/mediapipe/wasm/', import.meta.url);
  const bundleUrl = new URL('../vendor/mediapipe/vision_bundle.mjs', import.meta.url);
  const modelUrl = new URL('../vendor/mediapipe/pose_landmarker_lite.task', import.meta.url);
  const visibilityThreshold = 0.5;
  const bodyParts = {
    rodilla: {
      izquierdo: [[23, 'cadera izquierda'], [25, 'rodilla izquierda'], [27, 'tobillo izquierdo']],
      derecho: [[24, 'cadera derecha'], [26, 'rodilla derecha'], [28, 'tobillo derecho']],
    },
    cadera: {
      izquierdo: [[11, 'hombro izquierdo'], [23, 'cadera izquierda'], [25, 'rodilla izquierda']],
      derecho: [[12, 'hombro derecho'], [24, 'cadera derecha'], [26, 'rodilla derecha']],
    },
    codo: {
      izquierdo: [[11, 'hombro izquierdo'], [13, 'codo izquierdo'], [15, 'muñeca izquierda']],
      derecho: [[12, 'hombro derecho'], [14, 'codo derecho'], [16, 'muñeca derecha']],
    },
    hombro: {
      izquierdo: [[23, 'cadera izquierda'], [11, 'hombro izquierdo'], [13, 'codo izquierdo']],
      derecho: [[24, 'cadera derecha'], [12, 'hombro derecho'], [14, 'codo derecho']],
    },
  };

  let configurationPromise;
  let landmarker = null;
  let stream = null;
  let animationFrame = 0;
  let frameNumber = 0;
  let isStarting = false;
  let isRunning = false;
  let startAttempt = 0;
  let loginRedirectScheduled = false;
  let cameraConfig = null;
  let poseConnections = [];
  let calibrationReady = false;
  let fpsWindowStart = 0;
  let fpsFrameCount = 0;
  let pendingConfiguration = null;

  const setStatus = (message) => {
    status.textContent = message;
  };

  const readConfiguration = async () => {
    try {
      const response = await fetch(panel.dataset.configUrl, {
        method: 'GET',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: {
          Accept: 'application/json',
          'X-CSRFToken': csrfToken,
          'X-Requested-With': 'XMLHttpRequest',
        },
      });
      let data = null;
      try {
        data = await response.json();
      } catch {
        return {
          state: 'error',
          message: `No se pudo leer la respuesta de configuración (HTTP ${response.status}).`,
          unauthorized: response.status === 401,
        };
      }

      if (response.status === 401) {
        return {
          state: 'error',
          message: data?.error || 'Tu sesión expiró. Inicia sesión nuevamente.',
          unauthorized: true,
        };
      }
      if (!response.ok || !data?.success) {
        return {
          state: 'error',
          message: data?.error || `No se pudo consultar la configuración (HTTP ${response.status}).`,
          unauthorized: false,
        };
      }
      if (!['habilitado', 'no_compatible', 'sin_configurar'].includes(data.estado)) {
        return {
          state: 'error',
          message: 'El servidor devolvió un estado de configuración no válido.',
          unauthorized: false,
        };
      }
      return { state: data.estado, config: data, unauthorized: false };
    } catch {
      return {
        state: 'error',
        message: 'No se pudo consultar la configuración. Comprueba tu conexión e inténtalo de nuevo.',
        unauthorized: false,
      };
    }
  };

  const releaseCamera = () => {
    isRunning = false;
    if (animationFrame) window.cancelAnimationFrame(animationFrame);
    animationFrame = 0;
    if (stream) stream.getTracks().forEach((track) => track.stop());
    stream = null;
    cameraVideo.pause();
    cameraVideo.srcObject = null;
    cameraStage.hidden = true;
    configSummary.hidden = true;
    layout.classList.remove('posture-review-active');
    cameraFrame.style.aspectRatio = '';
    if (landmarker) landmarker.close();
    landmarker = null;
    poseConnections = [];
    calibrationReady = false;
    fpsFrameCount = 0;
    if (context) context.clearRect(0, 0, cameraCanvas.width, cameraCanvas.height);
    cameraCanvas.width = 0;
    cameraCanvas.height = 0;
  };

  const cameraErrorMessage = (error) => {
    if (error?.name === 'NotAllowedError' || error?.name === 'SecurityError') {
      return 'Permiso denegado. Habilita el acceso a la cámara en los permisos del navegador e inténtalo de nuevo.';
    }
    if (error?.name === 'NotFoundError' || error?.name === 'DevicesNotFoundError') {
      return 'No se encontró una cámara disponible.';
    }
    if (error?.name === 'NotReadableError' || error?.name === 'TrackStartError') {
      return 'Tu cámara está en uso por otra aplicación o pestaña. Ciérrala e inténtalo de nuevo.';
    }
    return 'No se pudo activar la cámara. Comprueba que esté disponible e inténtalo de nuevo.';
  };

  const requiredLandmarks = (config) => {
    const bySide = bodyParts[config.articulacion];
    if (!bySide) return null;
    const sides = config.lado === 'ambos'
      ? ['izquierdo', 'derecho']
      : config.lado === 'izquierdo' || config.lado === 'derecho'
        ? [config.lado]
        : [];
    if (!sides.length) return null;
    return sides.flatMap((side) => bySide[side]);
  };

  const isVisible = (landmarks, index) => (
    Number.isFinite(landmarks[index]?.visibility)
    && landmarks[index].visibility >= visibilityThreshold
  );

  const updateCalibration = (landmarks) => {
    const required = requiredLandmarks(cameraConfig);
    if (!required) {
      setStatus('La configuración recibida no contiene una articulación o lado válido.');
      return;
    }
    const missing = required
      .filter(([index]) => !isVisible(landmarks, index))
      .map(([, label]) => label);
    if (missing.length) {
      calibrationReady = false;
      const direction = cameraConfig.posicion_camara === 'perfil' ? 'perfil' : 'frente';
      setStatus(`No se distinguen bien: ${missing.join(', ')}. Aléjate un poco, ponte de ${direction} y enciende una luz.`);
      return;
    }
    if (!calibrationReady) {
      calibrationReady = true;
      setStatus('Encuadre listo. Se muestra el esqueleto; todavía no se comparan ángulos.');
    }
  };

  const drawPose = (landmarks) => {
    context.clearRect(0, 0, cameraCanvas.width, cameraCanvas.height);
    if (!landmarks?.length) {
      calibrationReady = false;
      const direction = cameraConfig.posicion_camara === 'perfil' ? 'perfil' : 'frente';
      setStatus(`No se detecta el cuerpo. Aléjate un poco, ponte de ${direction} y enciende una luz.`);
      return;
    }

    updateCalibration(landmarks);
    context.lineWidth = Math.max(2, cameraCanvas.width / 240);
    context.strokeStyle = '#2dd4bf';
    context.fillStyle = '#f97316';
    poseConnections.forEach((connection) => {
      const start = Array.isArray(connection) ? connection[0] : connection.start;
      const end = Array.isArray(connection) ? connection[1] : connection.end;
      if (!isVisible(landmarks, start) || !isVisible(landmarks, end)) return;
      context.beginPath();
      context.moveTo(landmarks[start].x * cameraCanvas.width, landmarks[start].y * cameraCanvas.height);
      context.lineTo(landmarks[end].x * cameraCanvas.width, landmarks[end].y * cameraCanvas.height);
      context.stroke();
    });

    landmarks.slice(0, 33).forEach((landmark, index) => {
      if (!isVisible(landmarks, index)) return;
      context.beginPath();
      context.arc(
        landmark.x * cameraCanvas.width,
        landmark.y * cameraCanvas.height,
        Math.max(3, cameraCanvas.width / 160),
        0,
        Math.PI * 2,
      );
      context.fill();
    });
  };

  const updatePerformance = (timestamp) => {
    fpsFrameCount += 1;
    if (timestamp - fpsWindowStart < 3000) return;
    const fps = fpsFrameCount * 1000 / (timestamp - fpsWindowStart);
    if (fps < 10) {
      setStatus('El rendimiento de la cámara es bajo. Puedes pulsar «Detener» para liberar la cámara.');
    } else if (calibrationReady) {
      setStatus('Encuadre listo. Se muestra el esqueleto; todavía no se comparan ángulos.');
    }
    fpsFrameCount = 0;
    fpsWindowStart = timestamp;
  };

  const processFrame = (timestamp) => {
    if (!isRunning || !landmarker) return;
    animationFrame = window.requestAnimationFrame(processFrame);
    frameNumber += 1;
    if (frameNumber % 2 !== 0 || cameraVideo.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) return;
    try {
      const result = landmarker.detectForVideo(cameraVideo, timestamp);
      drawPose(result.landmarks?.[0]);
      updatePerformance(timestamp);
    } catch {
      releaseCamera();
      setStatus('No se pudo procesar la imagen de la cámara. Detén e inténtalo de nuevo.');
    }
  };

  const startCamera = async (config) => {
    if (isStarting || isRunning) return;
    isStarting = true;
    const attempt = ++startAttempt;
    let phase = 'camera';
    cameraConfig = config;
    try {
      if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
        setStatus('Este navegador no permite usar la cámara aquí. Prueba en localhost o en una conexión HTTPS.');
        return;
      }
      if (!context) {
        setStatus('Este navegador no permite dibujar el esqueleto en el canvas.');
        return;
      }

      setStatus('Solicitando permiso para usar la cámara…');
      stream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: {
          facingMode: 'user',
          width: { ideal: 640, max: 640 },
          height: { ideal: 480, max: 480 },
        },
      });
      if (attempt !== startAttempt) {
        releaseCamera();
        return;
      }
      cameraVideo.srcObject = stream;
      await cameraVideo.play();
      if (cameraVideo.videoWidth > 640 || cameraVideo.videoHeight > 480) {
        throw new Error('La cámara superó la resolución máxima solicitada.');
      }
      cameraCanvas.width = cameraVideo.videoWidth;
      cameraCanvas.height = cameraVideo.videoHeight;
      cameraFrame.style.aspectRatio = `${cameraVideo.videoWidth} / ${cameraVideo.videoHeight}`;
      cameraStage.hidden = false;
      configSummary.hidden = false;
      layout.classList.add('posture-review-active');
      stream.getVideoTracks()[0]?.addEventListener('ended', () => {
        releaseCamera();
        setStatus('La cámara se desconectó. Puedes volver a intentarlo.');
      }, { once: true });

      phase = 'model';
      setStatus('Cargando el modelo de postura en este dispositivo…');
      const { FilesetResolver, PoseLandmarker } = await import(bundleUrl.href);
      const vision = await FilesetResolver.forVisionTasks(wasmUrl.href);
      landmarker = await PoseLandmarker.createFromOptions(vision, {
        baseOptions: { modelAssetPath: modelUrl.href },
        runningMode: 'VIDEO',
        numPoses: 1,
        minPoseDetectionConfidence: visibilityThreshold,
        minPosePresenceConfidence: visibilityThreshold,
        minTrackingConfidence: visibilityThreshold,
      });
      poseConnections = PoseLandmarker.POSE_CONNECTIONS;
      if (attempt !== startAttempt) {
        releaseCamera();
        return;
      }
      isRunning = true;
      frameNumber = 0;
      fpsWindowStart = performance.now();
      fpsFrameCount = 0;
      setStatus('Ajusta el encuadre para que se vean las articulaciones indicadas.');
      animationFrame = window.requestAnimationFrame(processFrame);
    } catch (error) {
      releaseCamera();
      if (phase === 'camera') {
        setStatus(cameraErrorMessage(error));
      } else {
        setStatus('No se pudo cargar el modelo o los archivos WASM locales. Actualiza la página e inténtalo de nuevo.');
      }
    } finally {
      isStarting = false;
    }
  };

  const handleButtonClick = async () => {
    const result = await configurationPromise;
    if (result.state === 'habilitado') {
      pendingConfiguration = result.config;
      const labels = {
        posicion_camara: { frente: 'Frente', perfil: 'Perfil' },
        articulacion: { rodilla: 'Rodilla', cadera: 'Cadera', codo: 'Codo', hombro: 'Hombro' },
        lado: { izquierdo: 'Izquierdo', derecho: 'Derecho', ambos: 'Ambos' },
      };
      const values = {
        posicion_camara: labels.posicion_camara[result.config.posicion_camara],
        articulacion: labels.articulacion[result.config.articulacion],
        lado: labels.lado[result.config.lado],
        angulo: `${result.config.angulo_min}°–${result.config.angulo_max}°`,
      };
      Object.entries(values).forEach(([key, value]) => {
        panel.querySelector(`[data-setup-config="${key}"]`).textContent = value;
        panel.querySelector(`[data-config-item="${key}"]`).textContent = value;
      });
      setupDialog.showModal();
      setupContinue.focus();
      return;
    }
    if (result.state === 'no_compatible') {
      setStatus('Función no disponible para este tipo de ejercicio');
      return;
    }
    if (result.state === 'sin_configurar') {
      setStatus('Tu fisioterapeuta aún no habilitó esta función para este ejercicio');
      return;
    }
    setStatus(result.message);
    if (result.unauthorized && !loginRedirectScheduled) {
      loginRedirectScheduled = true;
      window.setTimeout(() => window.location.assign(loginUrl), 1000);
    }
  };

  button.addEventListener('click', handleButtonClick);
  setupContinue.addEventListener('click', async () => {
    if (!pendingConfiguration) return;
    setupDialog.close();
    await startCamera(pendingConfiguration);
  });
  const closeSetupDialog = () => {
    setupDialog.close();
    button.focus();
  };
  setupCancel.addEventListener('click', closeSetupDialog);
  setupClose.addEventListener('click', closeSetupDialog);
  stopButton.addEventListener('click', () => {
    startAttempt += 1;
    releaseCamera();
    setStatus('Cámara detenida.');
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) return;
    const wasActive = isStarting || isRunning;
    startAttempt += 1;
    releaseCamera();
    if (wasActive) setStatus('Cámara detenida al ocultar la página.');
  });
  window.addEventListener('pagehide', () => {
    startAttempt += 1;
    releaseCamera();
  }, { once: true });

  configurationPromise = readConfiguration();
})();
