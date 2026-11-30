(() => {
  const panel = document.querySelector('.posture-config-panel');
  if (!panel) return;

  const form = document.getElementById('postureConfigForm');
  const status = document.getElementById('postureConfigStatus');
  const fields = form.elements;

  const setStatus = (message) => {
    status.textContent = message;
  };

  const loadConfiguration = async () => {
    try {
      const response = await fetch(panel.dataset.configUrl, {
        method: 'GET',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { Accept: 'application/json' },
      });
      const data = await response.json();
      if (!response.ok || !data.success) {
        setStatus(data.error || `No se pudo consultar la configuración (HTTP ${response.status}).`);
        return;
      }
      if (data.estado !== 'habilitado') {
        setStatus('Este ejercicio aún no está habilitado para tus pacientes.');
        return;
      }

      fields.namedItem('posicion_camara').value = data.posicion_camara;
      fields.namedItem('articulacion').value = data.articulacion;
      fields.namedItem('lado').value = data.lado;
      fields.namedItem('angulo_min').value = data.angulo_min;
      fields.namedItem('angulo_max').value = data.angulo_max;
      setStatus('Configuración actual cargada. Puedes revisarla y guardarla de nuevo.');
    } catch {
      setStatus('No se pudo consultar la configuración. Comprueba tu conexión e inténtalo de nuevo.');
    }
  };

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    const minAngle = fields.namedItem('angulo_min').valueAsNumber;
    const maxAngle = fields.namedItem('angulo_max').valueAsNumber;
    if (!Number.isInteger(minAngle) || !Number.isInteger(maxAngle) || minAngle > maxAngle) {
      setStatus('Ingresa ángulos enteros entre 0 y 180; el mínimo no puede superar al máximo.');
      return;
    }

    setStatus('Guardando la configuración…');
    await window.NexoSubmitLock.withLock(form, async () => {
      try {
        const response = await fetch(panel.dataset.configUrl, {
          method: 'PUT',
          credentials: 'same-origin',
          headers: {
            Accept: 'application/json',
            'Content-Type': 'application/json',
            'X-CSRFToken': panel.dataset.csrfToken,
            'X-Requested-With': 'XMLHttpRequest',
          },
          body: JSON.stringify({
            estado: 'habilitado',
            posicion_camara: fields.namedItem('posicion_camara').value,
            articulacion: fields.namedItem('articulacion').value,
            lado: fields.namedItem('lado').value,
            angulo_min: minAngle,
            angulo_max: maxAngle,
          }),
        });
        const data = await response.json();
        if (response.status === 401) {
          setStatus(data.error || 'Tu sesión expiró. Inicia sesión nuevamente.');
          return;
        }
        if (response.status === 403) {
          setStatus(data.error || 'Solo un médico activo puede configurar esta función.');
          return;
        }
        if (!response.ok || !data.success) {
          setStatus(data.error || `No se pudo guardar la configuración (HTTP ${response.status}).`);
          return;
        }
        setStatus('Listo: la revisión de postura quedó habilitada para los pacientes de este ejercicio.');
        window.showSuccess?.('Configuración guardada', 'La revisión de postura quedó habilitada para este ejercicio.');
      } catch {
        setStatus('No se pudo guardar la configuración. Comprueba tu conexión e inténtalo de nuevo.');
      }
    }, { label: 'Guardando…' });
  });

  loadConfiguration();
})();
