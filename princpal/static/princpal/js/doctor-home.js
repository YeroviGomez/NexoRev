(() => {
  const root = document.getElementById('inicioDoctorView');
  const dataElement = document.getElementById('dashboard-patient-data');
  if (!root || !dataElement) return;

  const byId = (id) => document.getElementById(id);
  const patientsList = byId('doctorPatientsList');
  const stageFilter = byId('doctorPatientFilter');
  const sortSelect = byId('doctorPatientSort');
  const modals = [...document.querySelectorAll('.doctor-form-modal')];
  let patients = [];
  let pendingRequests = [];
  let returnFocus = null;
  let selectedCalendarDate = '';

  const csrfToken = () => document.querySelector('meta[name="csrf-token"]')?.content || '';
  const openModal = (dialog, trigger) => {
    if (!dialog || dialog.open) return;
    returnFocus = trigger || document.activeElement;
    dialog.showModal();
    dialog.querySelector('input:not([type="hidden"]):not(:disabled), select:not(:disabled), textarea:not(:disabled), button:not([data-close-doctor-modal])')
      ?.focus();
  };
  const closeModal = (dialog) => {
    if (dialog?.open) dialog.close();
  };

  modals.forEach((dialog) => {
    dialog.setAttribute('aria-modal', 'true');
    dialog.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      closeModal(dialog);
    });
    dialog.addEventListener('click', (event) => {
      if (event.target === dialog) closeModal(dialog);
    });
    dialog.addEventListener('close', () => {
      if (returnFocus?.isConnected) returnFocus.focus();
      returnFocus = null;
    });
    dialog.querySelector('[data-close-doctor-modal]')?.addEventListener('click', () => closeModal(dialog));
  });

  document.addEventListener('click', (event) => {
    const trigger = event.target.closest('[data-open-doctor-modal]');
    if (!trigger) return;
    const dialog = byId(trigger.dataset.openDoctorModal);
    if (!dialog) return;
    if (trigger.hasAttribute('data-calendar-schedule') && selectedCalendarDate) {
      const sessionDate = dialog.querySelector('#sessionForm [name="fecha"]');
      if (sessionDate) sessionDate.value = `${selectedCalendarDate}T09:00`;
    }
    openModal(dialog, trigger);
  });

  document.addEventListener('calendar-date-selected', (event) => {
    selectedCalendarDate = event.detail?.date || '';
  });

  document.addEventListener('patient-profile-action', (event) => {
    const modalByForm = {
      evaluationForm: 'doctorEvaluationModal',
      goalForm: 'doctorGoalModal',
      sessionForm: 'doctorScheduleModal',
      routineForm: 'doctorRoutineModal',
    };
    const dialog = byId(modalByForm[event.detail?.formName]);
    if (dialog) openModal(dialog);
  });

  const latestPain = (patient) => {
    const evaluation = patient.evaluations?.at(-1);
    return evaluation ? evaluation.pain : patient.diagnosisPain;
  };
  const dueSessions = (patient) => (patient.sessions || [])
    .filter((session) => new Date(session.scheduledDate || session.date) <= new Date());
  const completedSessions = (patient) => dueSessions(patient)
    .filter((session) => session.status === 'completada').length;
  const lastCompletedSession = (patient) => (patient.sessions || [])
    .filter((session) => session.status === 'completada')
    .sort((left, right) => right.date.localeCompare(left.date))[0]?.date || '';
  const formatDate = (value) => value
    ? new Intl.DateTimeFormat('es-SV', { day: '2-digit', month: '2-digit', year: 'numeric' }).format(new Date(value))
    : 'Sin sesiones realizadas';
  const localDateKey = (date) => [
    date.getFullYear(),
    String(date.getMonth() + 1).padStart(2, '0'),
    String(date.getDate()).padStart(2, '0'),
  ].join('-');

  const createPatientCard = (patient) => {
    const card = document.createElement('article');
    card.className = 'patient-row patient-card';
    card.dataset.patientId = String(patient.id);
    card.dataset.state = patient.state;
    card.dataset.advance = String(patient.progress);
    card.dataset.age = String(patient.age || 0);
    card.dataset.name = patient.name.toLocaleLowerCase('es');
    card.dataset.sessions = String(completedSessions(patient));
    card.dataset.lastSession = lastCompletedSession(patient);

    const main = document.createElement('div');
    main.className = 'patient-main';
    const identity = document.createElement('div');
    const name = document.createElement('strong');
    name.textContent = patient.name;
    const details = document.createElement('small');
    details.textContent = `${patient.age || 0} años · ${patient.affectedZone || 'Sin zona registrada'}`;
    identity.append(name, details);

    const meta = document.createElement('div');
    meta.className = 'patient-meta';
    const state = document.createElement('span');
    state.className = 'patient-state';
    state.style.setProperty('--state-color', patient.stateColor);
    state.textContent = patient.stateDisplay;
    const progress = document.createElement('span');
    progress.className = 'patient-percent';
    progress.textContent = `${patient.progress}%`;
    meta.append(state, progress);
    main.append(identity, meta);

    const medicalDetails = document.createElement('dl');
    medicalDetails.className = 'doctor-patient-details';
    [
      ['Dolor actual', latestPain(patient) === null || latestPain(patient) === undefined
        ? 'Sin registro' : `${latestPain(patient)} / 10`],
      ['Asistencia', `${completedSessions(patient)} / ${dueSessions(patient).length} sesiones`],
      ['Última sesión', formatDate(lastCompletedSession(patient))],
    ].forEach(([labelText, valueText]) => {
      const item = document.createElement('div');
      const label = document.createElement('dt');
      label.textContent = labelText;
      const value = document.createElement('dd');
      value.textContent = valueText;
      item.append(label, value);
      medicalDetails.append(item);
    });

    const actions = document.createElement('div');
    actions.className = 'patient-actions';
    const record = document.createElement('button');
    record.type = 'button';
    record.className = 'secondary-btn patient-diagnosis-btn';
    record.dataset.openPatientRecord = patient.id;
    record.textContent = 'Ver expediente';
    actions.append(record);
    card.append(main, medicalDetails, actions);
    return card;
  };

  const applyPatientFilters = () => {
    if (!patientsList) return;
    const selectedStage = stageFilter.value;
    const sortValue = sortSelect.value;
    const filtered = patients.filter((patient) => (
      selectedStage === 'all' || patient.state === selectedStage
    ));
    filtered.sort((left, right) => {
      const byName = left.name.localeCompare(right.name, 'es');
      if (sortValue === 'avance_asc') return left.progress - right.progress || byName;
      if (sortValue === 'sesiones_desc') return completedSessions(right) - completedSessions(left) || byName;
      if (sortValue === 'ultima_sesion_desc') {
        return lastCompletedSession(right).localeCompare(lastCompletedSession(left)) || byName;
      }
      if (sortValue === 'nombre_asc') return byName;
      if (sortValue === 'nombre_desc') return -byName;
      if (sortValue === 'edad_asc') return (left.age || 0) - (right.age || 0) || byName;
      if (sortValue === 'edad_desc') return (right.age || 0) - (left.age || 0) || byName;
      return right.progress - left.progress || byName;
    });

    patientsList.replaceChildren(...filtered.map(createPatientCard));
    const empty = byId('doctorPatientsEmpty');
    if (empty) empty.hidden = filtered.length > 0;
    const status = byId('doctorFilterStatus');
    if (status) {
      const labels = {
        all: 'todas las etapas',
        inicial: 'etapa Inicial',
        en_proceso: 'etapa En proceso',
        avanzado: 'etapa Avanzado',
        finalizado: 'etapa Finalizado',
      };
      status.textContent = filtered.length
        ? `Mostrando ${filtered.length} paciente${filtered.length === 1 ? '' : 's'} de ${labels[selectedStage]}`
        : 'No hay pacientes en la etapa seleccionada';
    }
  };

  const updateSummary = () => {
    const today = localDateKey(new Date());
    const sessions = patients.flatMap((patient) => patient.sessions || []);
    byId('doctorTodaySessions').textContent = String(sessions.filter((session) => (
      (session.scheduledDate || session.date).slice(0, 10) === today
    )).length);
    byId('doctorPendingTickets').textContent = String(pendingRequests.length);
    byId('doctorOpenSessions').textContent = String(sessions.filter((session) => (
      session.status === 'programada'
    )).length);
  };

  const renderPatients = (nextPatients) => {
    patients = nextPatients;
    applyPatientFilters();
    updateSummary();
  };

  try {
    renderPatients(JSON.parse(dataElement.textContent || '[]'));
  } catch (error) {
    console.error('No se pudieron leer los datos iniciales de la consulta médica.', error);
  }

  stageFilter?.addEventListener('change', applyPatientFilters);
  sortSelect?.addEventListener('change', applyPatientFilters);
  document.addEventListener('doctor-dashboard-updated', (event) => {
    pendingRequests = event.detail?.pendingRequests || [];
    renderPatients(event.detail?.patients || []);
  });

  byId('doctorPatientsList')?.addEventListener('click', (event) => {
    const button = event.target.closest('[data-open-patient-record]');
    if (!button) return;
    event.preventDefault();
    event.stopPropagation();
    window.loadDoctorPatientRecord?.(button.dataset.openPatientRecord);
  });

  const addPatientForm = byId('doctorAddPatientForm');
  const existingPatientSelect = addPatientForm?.elements.namedItem('existing_patient_id');
  const newPatientFields = [...(addPatientForm?.querySelectorAll('[data-required-for-new]') || [])];
  const setNewPatientFieldsRequired = () => {
    const required = !existingPatientSelect?.value;
    newPatientFields.forEach((field) => {
      field.required = required;
    });
  };
  existingPatientSelect?.addEventListener('change', setNewPatientFieldsRequired);
  setNewPatientFieldsRequired();

  const allowedEmailDomains = new Set([
    'gmail.com', 'hotmail.com', 'outlook.com', 'live.com', 'yahoo.com',
    'icloud.com', 'protonmail.com', 'zoho.com', 'aol.com', 'gmx.com',
    'yandex.com', 'mail.com', 'fastmail.com', 'tutanota.com',
  ]);
  const normalizeNewPatientPhone = (value) => {
    let digits = value.trim().replace(/[\s-]/g, '');
    if (digits.startsWith('+503')) digits = digits.slice(4);
    else if (digits.startsWith('503')) digits = digits.slice(3);
    return /^[0-9]{8}$/.test(digits) ? `+503${digits}` : '';
  };

  addPatientForm?.addEventListener('submit', async (event) => {
    event.preventDefault();
    setNewPatientFieldsRequired();
    const feedback = byId('doctorAddPatientFeedback');
    feedback.textContent = '';
    if (!existingPatientSelect.value) {
      const emailInput = addPatientForm.elements.namedItem('email');
      const phoneInput = addPatientForm.elements.namedItem('telefono');
      const ageInput = addPatientForm.elements.namedItem('edad');
      const email = emailInput.value.trim().toLowerCase();
      const domain = email.split('@').pop();
      const minimumAge = 1;
      const age = Number(ageInput.value);
      const phone = normalizeNewPatientPhone(phoneInput.value);
      if (!email.includes('@') || !email.endsWith('.com') || !allowedEmailDomains.has(domain)) {
        feedback.textContent = 'Ingrese un correo válido.';
        emailInput.focus();
        return;
      }
      if (!phone) {
        feedback.textContent = 'Ingresa un teléfono válido de El Salvador.';
        phoneInput.focus();
        return;
      }
      if (!Number.isInteger(age) || age < minimumAge || age > 120) {
        feedback.textContent = 'La edad del paciente debe estar entre 1 y 120 años.';
        ageInput.focus();
        return;
      }
      emailInput.value = email;
      phoneInput.value = phone;
    }
    if (!addPatientForm.reportValidity()) return;
    await window.NexoSubmitLock.withLock(addPatientForm, async () => {
      try {
        const response = await fetch(addPatientForm.action, {
          method: 'POST',
          headers: { Accept: 'application/json' },
          body: new FormData(addPatientForm),
        });
        const data = await response.json();
        if (!response.ok || !data.success) throw new Error(data.message || data.error || 'No se pudo añadir al paciente.');
        if (existingPatientSelect.value) {
          existingPatientSelect.querySelector(`option[value="${CSS.escape(existingPatientSelect.value)}"]`)?.remove();
        }
        addPatientForm.reset();
        setNewPatientFieldsRequired();
        closeModal(byId('doctorAddPatientModal'));
        if (data.invitation_sent) {
          window.showSuccess('Invitación enviada', data.message);
        } else {
          window.showAlert('Paciente creado', data.message);
        }
        if (!await window.refreshDoctorDashboard?.()) {
          window.showAlert('Paciente actualizado', 'El paciente se guardó, pero Inicio no pudo actualizarse todavía.');
        }
      } catch (error) {
        feedback.textContent = error instanceof Error ? error.message : String(error);
      }
    }, { label: 'Registrando…' });
  });

  byId('inicioDoctorView')?.addEventListener('submit', async (event) => {
    const form = event.target.closest('.session-complete-form');
    if (!form) return;
    event.preventDefault();
    const submit = event.submitter;
    if (!submit || !form.reportValidity()) return;
    await window.NexoSubmitLock.withLock(form, async () => {
      try {
        const body = new FormData(form);
        body.set('estado', submit.value);
        const response = await fetch(form.action, {
          method: 'POST',
          headers: { Accept: 'application/json', 'X-CSRFToken': csrfToken() },
          body,
        });
        const data = await response.json();
        if (!response.ok || !data.success) throw new Error(data.error || 'No se pudo actualizar la sesión.');
        window.showSuccess('Sesión actualizada', `Estado: ${data.status_display}.`);
        window.dispatchEvent(new CustomEvent('calendar-session-status-updated', {
          detail: { sessionId: data.session_id, status: data.status, statusDisplay: data.status_display },
        }));
        if (!await window.refreshDoctorDashboard?.()) {
          window.showAlert('Sesión actualizada', 'El estado se guardó, pero Inicio no pudo actualizarse todavía.');
        }
      } catch (error) {
        window.showAlert('No se pudo actualizar la sesión', error instanceof Error ? error.message : String(error));
      }
    }, { label: 'Guardando…' });
  });

  document.addEventListener('doctor-form-saved', (event) => {
    const formId = event.detail?.formId;
    const dialogByForm = {
      evaluationForm: 'doctorEvaluationModal',
      goalForm: 'doctorGoalModal',
      sessionForm: 'doctorScheduleModal',
      routineForm: 'doctorRoutineModal',
    };
    closeModal(byId(dialogByForm[formId]));
  });

  const initialData = JSON.parse(dataElement.textContent || '[]');
  if (Array.isArray(initialData)) {
    pendingRequests = JSON.parse(byId('dashboard-reschedule-request-data')?.textContent || '[]');
    updateSummary();
  }
})();
