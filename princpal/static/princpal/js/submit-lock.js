(() => {
  const formStates = new WeakMap();
  const controlStates = new WeakMap();
  const inputShields = new WeakMap();
  const nativeTimeouts = new WeakMap();
  const lockAttribute = 'data-submitting';
  const defaultLabel = 'Guardando…';

  const isLocked = (element) => element?.getAttribute(lockAttribute) === 'true';
  const isSubmitControl = (element) => {
    if (element instanceof HTMLButtonElement) {
      return element.type === 'submit';
    }
    return element instanceof HTMLInputElement
      && ['submit', 'image'].includes(element.type);
  };

  const getSubmitControls = (form) => Array.from(form.elements).filter(isSubmitControl);
  const setAttributeState = (element, name, value) => {
    if (value === null) element.removeAttribute(name);
    else element.setAttribute(name, value);
  };

  const createInputShield = (input, label) => {
    const shield = document.createElement('span');
    shield.className = 'nexo-submit-lock-input-shield';
    shield.setAttribute('aria-hidden', 'true');
    shield.style.position = 'fixed';
    shield.style.zIndex = '2147483000';
    shield.style.pointerEvents = 'auto';
    shield.style.display = 'grid';
    shield.style.placeItems = 'center';
    const labelElement = document.createElement('span');
    labelElement.className = 'nexo-submit-lock-input-label';
    labelElement.textContent = label;
    const spinner = document.createElement('span');
    spinner.className = 'nexo-submit-lock-spinner';
    shield.append(labelElement, spinner);
    (input.closest('dialog') || input.parentElement || document.body).append(shield);

    const positionShield = () => {
      const rect = input.getBoundingClientRect();
      shield.style.left = `${rect.left}px`;
      shield.style.top = `${rect.top}px`;
      shield.style.width = `${rect.width}px`;
      shield.style.height = `${rect.height}px`;
    };
    positionShield();
    window.addEventListener('scroll', positionShield, true);
    window.addEventListener('resize', positionShield);
    inputShields.set(shield, { input, positionShield });
    return shield;
  };

  const lockControl = (control, label) => {
    if (isLocked(control)) return;

    const rect = control.getBoundingClientRect();
    const isSubmitInput = control instanceof HTMLInputElement
      && ['submit', 'image'].includes(control.type);
    const state = {
      submitting: control.getAttribute(lockAttribute),
      ariaDisabled: control.getAttribute('aria-disabled'),
      ariaBusy: control.getAttribute('aria-busy'),
      ariaLabel: control.getAttribute('aria-label'),
      width: control.style.width,
      minWidth: control.style.minWidth,
      boxSizing: control.style.boxSizing,
      pointerEvents: control.style.pointerEvents,
      position: control.style.position,
      children: null,
      shield: null,
    };
    controlStates.set(control, state);

    control.setAttribute(lockAttribute, 'true');
    control.setAttribute('aria-disabled', 'true');
    control.setAttribute('aria-busy', 'true');
    control.style.pointerEvents = 'none';
    if (rect.width > 0 && (!(control instanceof HTMLInputElement) || isSubmitInput)) {
      control.style.width = `${rect.width}px`;
      control.style.minWidth = `${rect.width}px`;
      control.style.boxSizing = 'border-box';
    }

    if (isSubmitInput) {
      control.classList.add('nexo-submit-lock-input');
      control.setAttribute('aria-label', label);
      state.shield = createInputShield(control, label);
      return;
    }
    if (control instanceof HTMLInputElement) {
      control.classList.add('nexo-submit-locked-control');
      return;
    }

    const hasVisibleLabel = Boolean(control.textContent.trim());
    state.children = Array.from(control.childNodes);
    control.replaceChildren();
    if (hasVisibleLabel) {
      const labelElement = document.createElement('span');
      labelElement.className = 'nexo-submit-lock-label';
      labelElement.textContent = label;
      control.append(labelElement);
    } else {
      control.classList.add('nexo-submit-lock-icon-only');
    }
    const spinner = document.createElement('span');
    spinner.className = 'nexo-submit-lock-spinner';
    spinner.setAttribute('aria-hidden', 'true');
    const shield = document.createElement('span');
    shield.className = 'nexo-submit-lock-shield';
    shield.setAttribute('aria-hidden', 'true');
    shield.append(spinner);
    control.append(shield);
    if (getComputedStyle(control).position === 'static') {
      control.style.position = 'relative';
    }
    control.classList.add('nexo-submit-locked');
    control.setAttribute('aria-label', label);
  };

  const unlockControl = (control) => {
    const state = controlStates.get(control);
    if (!state) return;

    setAttributeState(control, lockAttribute, state.submitting);
    setAttributeState(control, 'aria-disabled', state.ariaDisabled);
    setAttributeState(control, 'aria-busy', state.ariaBusy);
    setAttributeState(control, 'aria-label', state.ariaLabel);
    control.style.width = state.width;
    control.style.minWidth = state.minWidth;
    control.style.boxSizing = state.boxSizing;
    control.style.pointerEvents = state.pointerEvents;

    if (control instanceof HTMLInputElement) {
      control.classList.remove('nexo-submit-lock-input', 'nexo-submit-locked-control');
      if (state.shield) {
        const shieldState = inputShields.get(state.shield);
        if (shieldState) {
          window.removeEventListener('scroll', shieldState.positionShield, true);
          window.removeEventListener('resize', shieldState.positionShield);
          inputShields.delete(state.shield);
        }
        state.shield.remove();
      }
    } else {
      control.replaceChildren(...state.children);
      control.classList.remove('nexo-submit-locked', 'nexo-submit-lock-icon-only');
      control.style.position = state.position;
    }
    controlStates.delete(control);
  };

  const lock = (target, options = {}) => {
    if (!(target instanceof HTMLElement) || isLocked(target)) return false;
    const form = target instanceof HTMLFormElement ? target : null;
    const label = options.label
      || target.dataset.lockLabel
      || form?.dataset.lockLabel
      || defaultLabel;

    if (form) {
      const controls = getSubmitControls(form);
      const state = {
        submitting: form.getAttribute(lockAttribute),
        ariaBusy: form.getAttribute('aria-busy'),
        controls,
      };
      formStates.set(form, state);
      form.setAttribute(lockAttribute, 'true');
      form.setAttribute('aria-busy', 'true');
      controls.forEach((control) => {
        lockControl(control, control.dataset.lockLabel || label);
      });
    } else {
      lockControl(target, label);
    }
    return true;
  };

  const unlock = (target) => {
    if (!(target instanceof HTMLElement)) return;
    if (target instanceof HTMLFormElement) {
      const state = formStates.get(target);
      if (!state) return;
      state.controls.forEach(unlockControl);
      setAttributeState(target, lockAttribute, state.submitting);
      setAttributeState(target, 'aria-busy', state.ariaBusy);
      formStates.delete(target);
      const timeout = nativeTimeouts.get(target);
      if (timeout) {
        window.clearTimeout(timeout);
        nativeTimeouts.delete(target);
      }
      return;
    }
    unlockControl(target);
  };

  const withLock = async (target, asyncFn, options = {}) => {
    if (!lock(target, options)) return undefined;
    let succeeded = false;
    try {
      const result = await asyncFn();
      succeeded = true;
      return result;
    } finally {
      if (!succeeded || !options.keepLockedOnSuccess) unlock(target);
    }
  };

  const lockedElementFrom = (target) => {
    if (!(target instanceof Element)) return null;
    const direct = target.closest(`[${lockAttribute}="true"]`);
    if (direct) return direct;
    for (let element = target; element; element = element.parentElement) {
      const shieldState = inputShields.get(element);
      if (shieldState && isLocked(shieldState.input)) return shieldState.input;
    }
    return null;
  };

  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || event.defaultPrevented) return;
    const method = (form.getAttribute('method') || 'get').toLowerCase();
    if (method === 'get' || method === 'dialog' || form.hasAttribute('data-no-lock')) return;
    if (isLocked(form)) {
      event.preventDefault();
      return;
    }
    lock(form);
    const timeout = window.setTimeout(() => unlock(form), 20000);
    nativeTimeouts.set(form, timeout);
  });

  document.addEventListener('click', (event) => {
    const locked = lockedElementFrom(event.target);
    if (!locked) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);

  document.addEventListener('keydown', (event) => {
    if (!['Enter', ' '].includes(event.key)) return;
    const locked = lockedElementFrom(event.target);
    if (!locked) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);

  document.addEventListener('keyup', (event) => {
    if (event.key !== ' ') return;
    const locked = lockedElementFrom(event.target);
    if (!locked) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);

  window.addEventListener('pageshow', (event) => {
    if (!event.persisted) return;
    document.querySelectorAll(`[${lockAttribute}="true"]`).forEach((element) => unlock(element));
  });

  window.NexoSubmitLock = { lock, unlock, withLock };
})();
