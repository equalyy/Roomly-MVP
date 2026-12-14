// Поведение интерфейса после загрузки HTML: подтверждения, часы, галереи и редактор комнаты.
// Сервер сохраняет данные и повторно проверяет ограничения; здесь обновляется отображение страницы.

// Общее окно подтверждения для удаления, отмены брони и завершения приложения.
// Форма запоминается и отправляется только после согласия пользователя.
const dialog = document.querySelector("#confirm-dialog");
let pendingForm;

document.querySelectorAll("form[data-confirm]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    pendingForm = form;
    document.querySelector("#confirm-text").textContent = form.dataset.confirm;
    dialog.showModal();
    document.querySelector("#confirm-no").focus();
  });
});

document
  .querySelector("#confirm-no")
  .addEventListener("click", () => dialog.close());
document.querySelector("#confirm-yes").addEventListener("click", () => {
  if (pendingForm) pendingForm.submit();
});
dialog.addEventListener("close", () => {
  pendingForm = undefined;
});

// При выборе рабочего места вместимость фиксируется на одном человеке.
const resourceKind = document.querySelector("#kind");
const capacity = document.querySelector("#capacity");
if (resourceKind && capacity) {
  // Согласует значение и доступность поля вместимости с выбранным типом комнаты.
  const updateCapacity = () => {
    capacity.readOnly = resourceKind.value === "desk";
    if (capacity.readOnly) capacity.value = "1";
  };
  resourceKind.addEventListener("change", updateCapacity);
  updateCapacity();
}

// После серверной проверки переводим фокус к первому полю с ошибкой.
const firstError = document.querySelector('[aria-invalid="true"]');
if (firstError) firstError.focus();

// Московские часы используют время сервера и явно заданный часовой пояс,
// поэтому часовой пояс компьютера пользователя не меняет показания.
const moscowClock = document.querySelector("#moscow-clock");
if (moscowClock) {
  const timeFormatter = new Intl.DateTimeFormat("ru-RU", {
    timeZone: "Europe/Moscow",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  const dateFormatter = new Intl.DateTimeFormat("ru-RU", {
    timeZone: "Europe/Moscow",
    day: "numeric",
    month: "long",
    year: "numeric",
  });
  // Отсчитываем прошедшее время монотонным performance.now(), сохраняя серверную опорную дату.
  let serverTime = Date.parse(moscowClock.dataset.serverTime);
  let synchronizedAt = performance.now();
  // Обновляет часы без секунд и подпись даты, в том числе при наступлении нового дня.
  const updateClock = () => {
    const date = new Date(serverTime + performance.now() - synchronizedAt);
    const text = timeFormatter.format(date);
    if (moscowClock.textContent !== text) moscowClock.textContent = text;
    moscowClock.dateTime = date.toISOString();
    const parts = Object.fromEntries(
      dateFormatter.formatToParts(date).map((part) => [part.type, part.value]),
    );
    const dateLabel = document.querySelector("#moscow-date");
    dateLabel.textContent = `${parts.day} ${parts.month} ${parts.year}`;
    dateLabel.dateTime = date.toISOString();
  };
  // Запрашивает /clock и учитывает половину времени ответа как приближённую задержку связи.
  const synchronizeClock = async () => {
    const sentAt = performance.now();
    try {
      const response = await fetch(moscowClock.dataset.clockUrl, {
        cache: "no-store",
      });
      if (!response.ok) return;
      const result = await response.json();
      const receivedAt = performance.now();
      serverTime = Date.parse(result.now) + (receivedAt - sentAt) / 2;
      synchronizedAt = receivedAt;
      updateClock();
    } catch {
      // При недоступном сервере продолжаем отсчёт от последней успешной синхронизации.
    }
  };
  updateClock();
  synchronizeClock();
  // Часы перерисовываются каждую секунду, а сверка с сервером выполняется раз в минуту.
  window.setInterval(updateClock, 1000);
  window.setInterval(synchronizeClock, 60000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) synchronizeClock();
  });
}

// Показывает один снимок по циклическому индексу, обновляет счётчик и видимость стрелок.
// Одна функция используется карточками комнат и предпросмотром загруженных фотографий.
const showGalleryPhoto = (gallery, index) => {
  const images = [...gallery.querySelectorAll(".gallery-image")];
  const active = images.length ? (index + images.length) % images.length : 0;
  images.forEach((image, photoIndex) => {
    image.hidden = photoIndex !== active;
  });
  gallery.dataset.activeIndex = String(active);
  gallery.querySelector(".gallery-counter").textContent =
    `${active + 1} / ${images.length}`;
  gallery.querySelector(".gallery-controls").hidden = images.length < 2;
};
// Делегирование кликов позволяет листать также снимки, добавленные в галерею позднее.
document.querySelectorAll("[data-gallery]").forEach((gallery) => {
  gallery.addEventListener("click", (event) => {
    const button = event.target.closest(".gallery-next, .gallery-prev");
    if (!button) return;
    const direction = button.classList.contains("gallery-next") ? 1 : -1;
    showGalleryPhoto(
      gallery,
      Number(gallery.dataset.activeIndex || 0) + direction,
    );
  });
});

// Редактор обложки работает только на странице формы комнаты.
// Данные FormData превращаются в CSS-классы интерьера либо локальные предпросмотры файлов.
const roomForm = document.querySelector("#room-form");
if (roomForm) {
  const interiorPreview = document.querySelector("#interior-preview");
  const photoPreview = document.querySelector("#photo-preview");
  const photoInput = document.querySelector("#photos");
  const photoError = document.querySelector("#photo-client-error");
  const gallery = photoPreview.querySelector("[data-gallery]");
  let objectUrls = [];

  // Переключает режим «интерьер/фото», доступность загрузки и классы деталей интерьера.
  const updateRoomPreview = () => {
    const values = new FormData(roomForm);
    const photoMode = values.get("visual_mode") === "photos";
    photoInput.disabled = !photoMode;
    document.querySelector("#interior-options").hidden = photoMode;
    document.querySelector("#photo-options").hidden = !photoMode;
    interiorPreview.hidden = photoMode;
    photoPreview.hidden = !photoMode;
    const art = interiorPreview.querySelector(".resource-art");
    const theme = [...art.classList].find((name) => name.startsWith("theme-"));
    art.className = [
      "resource-art",
      values.get("kind"),
      theme,
      `interior-${values.get("interior_theme")}`,
      `table-${values.get("table_size")}`,
      `shape-${values.get("table_shape")}`,
      `board-${values.get("board_kind")}`,
      values.has("has_plants") ? "" : "without-plants",
    ].join(" ");
  };

  // Совмещает оставленные сохранённые снимки с новыми файлами, проверяет лимиты
  // и перестраивает галерею. Object URL показывает локальный файл ещё до отправки серверу.
  const updatePhotoPreview = () => {
    // Освобождаем прежние временные ссылки перед созданием нового предпросмотра.
    objectUrls.forEach((url) => URL.revokeObjectURL(url));
    objectUrls = [];
    const removed = new Set(
      [...roomForm.querySelectorAll('[name="remove_photos"]:checked')].map(
        (input) => input.value,
      ),
    );
    const saved = [...roomForm.querySelectorAll("[data-saved-photo]")].filter(
      (image) => !removed.has(image.dataset.savedPhoto),
    );
    const files = [...photoInput.files];
    let message = "";
    if (saved.length + files.length > 3)
      message =
        "Можно сохранить до 3 фотографий. Удалите лишние перед добавлением новых.";
    if (files.some((file) => file.size > 5 * 1024 * 1024))
      message = "Размер одной фотографии — до 5 МБ.";
    photoError.textContent = message;
    photoInput.setCustomValidity(message);
    const sources = saved.map((image) => image.src);
    files.slice(0, 3).forEach((file) => {
      if (!["image/jpeg", "image/png", "image/webp"].includes(file.type))
        return;
      const url = URL.createObjectURL(file);
      objectUrls.push(url);
      sources.push(url);
    });
    const container = gallery.querySelector(".gallery-images");
    container.replaceChildren();
    sources.slice(0, 3).forEach((source, index) => {
      const image = document.createElement("img");
      image.className = "gallery-image";
      image.src = source;
      image.alt = `Предпросмотр комнаты — фото ${index + 1}`;
      container.append(image);
    });
    showGalleryPhoto(gallery, 0);
    photoPreview.querySelector(".photo-empty").hidden = sources.length > 0;
    roomForm.querySelectorAll(".saved-photo").forEach((label) => {
      label.classList.toggle(
        "marked-for-removal",
        label.querySelector("input").checked,
      );
    });
  };

  // Изменение любого параметра сразу обновляет интерьер; файлы и отметки удаления обновляют фото.
  roomForm.addEventListener("change", (event) => {
    updateRoomPreview();
    if (event.target === photoInput || event.target.name === "remove_photos")
      updatePhotoPreview();
  });
  // При ошибке файлов возвращаем пользователя к режиму фотографий и показываем пояснение.
  roomForm.addEventListener("submit", (event) => {
    if (!photoInput.checkValidity()) {
      event.preventDefault();
      roomForm.querySelector('[name="visual_mode"][value="photos"]').checked =
        true;
      updateRoomPreview();
      photoInput.reportValidity();
    }
  });
  // Уход со страницы освобождает временные файлы, а возврат из кеша браузера восстанавливает превью.
  window.addEventListener("pagehide", () =>
    objectUrls.forEach((url) => URL.revokeObjectURL(url)),
  );
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) {
      updateRoomPreview();
      updatePhotoPreview();
    }
  });
  updateRoomPreview();
  updatePhotoPreview();
}

// Полная очистка имеет отдельное подтверждение. Сервер выдаёт одноразовый токен и задержку,
// а браузер показывает отсчёт и меняет серую кнопку на красную после его завершения.
const clearDialog = document.querySelector("#clear-dialog");
if (clearDialog) {
  const clearForm = document.querySelector("#clear-form");
  const clearButton = document.querySelector("#clear-submit");
  const clearStatus = document.querySelector("#clear-status");
  const clearToken = document.querySelector("#clear-token");
  let clearTimer;
  let clearRequest;

  // Останавливает старый таймер и запрос, сбрасывает токен и блокирует удаление.
  // Вызывается как при открытии, так и при закрытии окна подтверждения.
  const resetClear = () => {
    window.clearInterval(clearTimer);
    clearRequest?.abort();
    clearRequest = undefined;
    clearButton.disabled = true;
    clearButton.classList.remove("armed");
    clearButton.textContent = "Удалить всё · 3 с";
    clearStatus.textContent = "Подтвердить удаление можно через 3 с.";
    clearToken.value = "";
  };

  document.querySelector("#clear-open").addEventListener("click", async () => {
    resetClear();
    clearDialog.showModal();
    document.querySelector("#clear-cancel").focus();
    // Отмена запроса и проверка controller не дают старому ответу активировать повторно открытое окно.
    const controller = new AbortController();
    clearRequest = controller;
    try {
      const response = await fetch(clearForm.dataset.prepareUrl, {
        method: "POST",
        body: new URLSearchParams({
          csrf_token: clearForm.elements.csrf_token.value,
        }),
        signal: controller.signal,
      });
      if (!response.ok) throw new Error("Не удалось подготовить очистку.");
      const confirmation = await response.json();
      if (!clearDialog.open || clearRequest !== controller) return;
      clearToken.value = confirmation.token;
      const deadline = performance.now() + confirmation.delay_ms;
      let lastRemaining;
      // Считает оставшиеся секунды от фиксированного срока, а не по числу срабатываний таймера.
      const updateCountdown = () => {
        const remaining = Math.max(
          0,
          Math.ceil((deadline - performance.now()) / 1000),
        );
        if (remaining === lastRemaining) return;
        lastRemaining = remaining;
        if (remaining > 0) {
          clearButton.textContent = `Удалить всё · ${remaining} с`;
          clearStatus.textContent = `Подтвердить удаление можно через ${remaining} с.`;
          return;
        }
        window.clearInterval(clearTimer);
        clearButton.disabled = false;
        // Класс armed включает неоновый красный цвет и свечение из style.css.
        clearButton.classList.add("armed");
        clearButton.textContent = "Удалить всё навсегда";
        clearStatus.textContent =
          "Отсчёт завершён. Можно подтвердить удаление.";
      };
      updateCountdown();
      clearTimer = window.setInterval(updateCountdown, 100);
    } catch (error) {
      if (error.name === "AbortError") return;
      clearStatus.textContent =
        "Не удалось подготовить очистку. Закройте окно и попробуйте снова.";
      clearButton.textContent = "Очистка недоступна";
    }
  });

  document
    .querySelector("#clear-cancel")
    .addEventListener("click", () => clearDialog.close());
  clearDialog.addEventListener("close", resetClear);
  // Не отправляем заблокированную форму и защищаем подтверждённое удаление от повторного клика.
  clearForm.addEventListener("submit", (event) => {
    if (clearButton.disabled) {
      event.preventDefault();
      return;
    }
    clearButton.disabled = true;
    clearButton.classList.remove("armed");
    clearButton.textContent = "Удаление…";
  });
}
