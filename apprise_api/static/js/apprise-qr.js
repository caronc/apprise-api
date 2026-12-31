/*
 * Builds Apprise Mobile URLs and branded QR codes with the vendored `qrcode`
 * library. Callers supply translated labels because this file is not processed
 * as a Django template.
 */
(function (global) {
  "use strict";

  function encodePart(value) {
    return encodeURIComponent(value || "");
  }

  // A leading colon preserves a known username when its password is unavailable.
  function buildUserInfo(username, password) {
    if (username && password) {
      return encodePart(username) + ":" + encodePart(password) + "@";
    }
    if (password) {
      return encodePart(password) + "@";
    }
    if (username) {
      return ":" + encodePart(username) + "@";
    }
    return "";
  }

  function buildAppriseMobileUrl(parts) {
    const scheme = parts.secure ? "apprises" : "apprise";
    const userinfo = buildUserInfo(parts.username, parts.password);
    const host = parts.host || "";
    const base = parts.base || "";
    const configId = encodePart(parts.configId);
    return scheme + "://" + userinfo + host + base + "/" + configId;
  }

  // Trust the server's flag instead of inferring which credentials were used.
  function usesAdminCredentials(data) {
    return Boolean(data && data.uses_admin_credentials === true);
  }

  // Read the shared warning text rendered once in base.html.
  function adminCredentialsWarning() {
    const source = global.document && global.document.getElementById("apprise-mobile-admin-warning-copy");
    return {
      title: (source && source.dataset.title) || "",
      text: (source && source.dataset.text) || ""
    };
  }

  // The page-language note explaining why a QR code leaves the password out.
  function passwordNoteHtml() {
    const source = global.document && global.document.getElementById("apprise-mobile-password-note");
    return source ? source.innerHTML.trim() : "";
  }

  // Shorten the Config ID while keeping enough context to identify it.
  function redactConfigId(url) {
    const value = String(url || "");
    const suffixAt = value.search(/[?#]/);
    const core = suffixAt >= 0 ? value.slice(0, suffixAt) : value;
    const suffix = suffixAt >= 0 ? value.slice(suffixAt) : "";
    const slashAt = core.lastIndexOf("/");
    const configId = slashAt >= 0 ? core.slice(slashAt + 1) : "";
    if (!configId) {
      return value;
    }
    // Counted in letters as they are read, not as they are encoded.
    let letters = Array.from(configId);
    try {
      letters = Array.from(decodeURIComponent(configId));
    } catch (e) {
      // Not an encoded Config ID; it is shortened as it is.
    }
    const shortened = letters.length > 2
      ? letters[0] + "..." + letters[letters.length - 1]
      : "*".repeat(letters.length);
    return core.slice(0, slashAt + 1) + shortened + suffix;
  }

  // Keep secrets in the QR payload while concealing the displayed URL.
  function redactMobileUrl(url) {
    const match = String(url || "").match(/^((?:apprise|apprises):\/\/)([^/@]*)@(.*)$/i);
    if (!match) {
      return redactConfigId(url);
    }
    const userinfo = match[2];
    const separator = userinfo.indexOf(":");
    let redacted;
    if (userinfo.charAt(0) === ":") {
      redacted = userinfo.slice(1) + ":*****";
    } else if (separator >= 0) {
      redacted = userinfo.slice(0, separator) + ":*****";
    } else {
      redacted = "*****";
    }
    return redactConfigId(match[1] + redacted + "@" + match[3]);
  }

  // Draw the password marker inside the white area already reserved for the
  // logo. This keeps the QR modules untouched and includes the marker when the
  // canvas is saved or shared as an image.
  function drawPasswordBadge(ctx, cx, cy, logoSize) {
    const radius = logoSize * 0.2;
    const badgeX = cx + logoSize * 0.28;
    const badgeY = cy - logoSize * 0.28;

    ctx.save();
    ctx.fillStyle = "#ffffff";
    ctx.beginPath();
    ctx.arc(badgeX, badgeY, radius * 1.1, 0, Math.PI * 2);
    ctx.fill();

    ctx.fillStyle = "#f4a52a";
    ctx.beginPath();
    ctx.arc(badgeX, badgeY, radius, 0, Math.PI * 2);
    ctx.fill();

    ctx.strokeStyle = "#4a3307";
    ctx.lineWidth = Math.max(2, logoSize * 0.035);
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.beginPath();
    ctx.arc(badgeX - radius * 0.3, badgeY, radius * 0.22, 0, Math.PI * 2);
    ctx.moveTo(badgeX - radius * 0.08, badgeY);
    ctx.lineTo(badgeX + radius * 0.52, badgeY);
    ctx.moveTo(badgeX + radius * 0.24, badgeY);
    ctx.lineTo(badgeX + radius * 0.24, badgeY + radius * 0.22);
    ctx.moveTo(badgeX + radius * 0.46, badgeY);
    ctx.lineTo(badgeX + radius * 0.46, badgeY + radius * 0.18);
    ctx.stroke();
    ctx.restore();
  }

  // High error correction leaves room for the center logo. Oversized payloads
  // become rejected promises so every caller can handle them the same way.
  function drawQrToCanvas(canvas, text, options) {
    try {
      const opts = options || {};
      const cellPx = opts.cellPx || 8;
      // Keep the QR spec's four-module blank border for reliable camera scans.
      const margin = opts.margin != null ? opts.margin : cellPx * 4;
      const qr = global.qrcode(0, "H");
      qr.addData(text);
      qr.make();

      const count = qr.getModuleCount();
      const size = count * cellPx + margin * 2;
      canvas.width = size;
      canvas.height = size;

      const ctx = canvas.getContext("2d");
      ctx.fillStyle = opts.background || "#ffffff";
      ctx.fillRect(0, 0, size, size);
      ctx.fillStyle = opts.foreground || "#000000";
      for (let row = 0; row < count; row += 1) {
        for (let col = 0; col < count; col += 1) {
          if (qr.isDark(row, col)) {
            ctx.fillRect(margin + col * cellPx, margin + row * cellPx, cellPx, cellPx);
          }
        }
      }

      // Sized relative to the finished canvas so the logo and key scale with it.
      const logoSize = Math.round(size * (opts.logoScale || 0.22));
      const cx = size / 2;
      const cy = size / 2;

      function clearCenter() {
        ctx.save();
        ctx.fillStyle = "#ffffff";
        ctx.beginPath();
        ctx.arc(cx, cy, Math.round(logoSize * 0.62), 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }

      // Mark a password-bearing code at once, so it can never be seen, saved,
      // or scanned without its key, even if the logo is slow or fails to load.
      if (opts.includesPassword) {
        clearCenter();
        drawPasswordBadge(ctx, cx, cy, logoSize);
      }

      if (!opts.logoSrc) {
        return Promise.resolve(canvas);
      }

      return new Promise(function (resolve) {
        const img = new Image();
        img.onload = function () {
          clearCenter();
          ctx.drawImage(img, cx - logoSize / 2, cy - logoSize / 2, logoSize, logoSize);
          if (opts.includesPassword) {
            // Keep the key above the logo
            drawPasswordBadge(ctx, cx, cy, logoSize);
          }
          resolve(canvas);
        };
        img.onerror = function () {
          // A missing logo never blocks the QR code, and the key is already drawn.
          resolve(canvas);
        };
        img.src = opts.logoSrc;
      });
    } catch (error) {
      return Promise.reject(error);
    }
  }

  // Draw the shared popup and connect its copy button after it opens.
  function showPopup(options) {
    const canvasId = "apprise-qr-canvas-" + Math.random().toString(36).slice(2);
    const html =
      '<div class="apprise-qr-popup">' +
        '<div class="apprise-qr-art">' +
          '<canvas id="' + canvasId + '" class="apprise-qr-canvas"></canvas>' +
        "</div>" +
        '<div class="apprise-qr-url-row">' +
          // A read-only box, like the site's other fields; its text can be selected.
          '<textarea class="apprise-qr-url" rows="1" readonly spellcheck="false" ' +
            'aria-label="' + (options.urlLabel || "") + '"></textarea>' +
          '<span class="apprise-qr-url-actions">' +
            // data-privacy-eye: shown and left out while Privacy Mode is off.
            '<button type="button" class="btn-flat btn-small apprise-qr-visibility" data-privacy-eye ' +
              'aria-pressed="false" aria-label="' + (options.showUrlLabel || "") +
              '" title="' + (options.showUrlLabel || "") + '">' +
              '<i class="material-icons" aria-hidden="true">visibility_off</i>' +
            "</button>" +
            '<button type="button" class="btn-flat btn-small apprise-qr-copy" ' +
              'aria-label="' + (options.copyLabel || "") + '" title="' + (options.copyLabel || "") + '">' +
              '<i class="material-icons" aria-hidden="true">content_copy</i>' +
            "</button>" +
          "</span>" +
        "</div>" +
        (options.note
          ? '<div class="apprise-qr-note' + (options.warning ? " apprise-qr-note--warning" : "") +
            '">' +
              (options.warning && options.warningIconHtml
                ? '<span class="apprise-qr-warning-icon">' + options.warningIconHtml + "</span>"
                : "") +
              '<span class="apprise-qr-note-copy">' +
                (options.warning && options.warningTitle
                  ? '<strong class="apprise-qr-warning-title">' + options.warningTitle + "</strong>"
                  : "") +
                '<span class="apprise-qr-note-text">' + options.note + "</span>" +
              "</span>" +
            "</div>"
          : "") +
      "</div>";

    return global.appriseFire(
      Object.assign(
        {
          title: options.title,
          html: html,
          customClass: {popup: "apprise-popup--qr"},
          focusConfirm: false,
          didOpen: function () {
            const container = global.Swal.getHtmlContainer();
            if (!container) {
              return;
            }
            const canvas = container.querySelector("#" + canvasId);
            const urlEl = container.querySelector(".apprise-qr-url");
            const visibilityBtn = container.querySelector(".apprise-qr-visibility");
            const copyBtn = container.querySelector(".apprise-qr-copy");
            // Show this URL in the box, which grows to fit it.
            function showUrl(text) {
              urlEl.value = text;
              urlEl.style.height = "auto";
              // The box's height includes its border as well as the text.
              urlEl.style.height = urlEl.scrollHeight + urlEl.offsetHeight - urlEl.clientHeight + "px";
            }
            if (urlEl) {
              showUrl(redactMobileUrl(options.url));
            }
            if (visibilityBtn && urlEl) {
              visibilityBtn.addEventListener("click", function () {
                const reveal = visibilityBtn.getAttribute("aria-pressed") !== "true";
                showUrl(reveal ? options.url : redactMobileUrl(options.url));
                visibilityBtn.setAttribute("aria-pressed", reveal ? "true" : "false");
                visibilityBtn.setAttribute(
                  "aria-label",
                  reveal ? (options.hideUrlLabel || "") : (options.showUrlLabel || "")
                );
                visibilityBtn.title = visibilityBtn.getAttribute("aria-label");
                visibilityBtn.querySelector("i").textContent = reveal
                  ? "visibility"
                  : "visibility_off";
              });
            }
            if (canvas) {
              drawQrToCanvas(canvas, options.url, {
                logoSrc: options.logoSrc,
                includesPassword: options.includesPassword
              }).catch(function () {
                // Keep an oversized URL copyable when no QR can be drawn.
                if (canvas.parentNode) {
                  const errorEl = document.createElement("p");
                  errorEl.className = "apprise-qr-error";
                  errorEl.textContent = options.qrErrorMessage || "";
                  canvas.parentNode.replaceChild(errorEl, canvas);
                }
              });
            }
            if (copyBtn) {
              copyBtn.addEventListener("click", function () {
                global.appriseCopyToClipboard(options.url, options.copyMessage);
              });
            }
          }
        },
        options.fireOverrides || {}
      )
    );
  }

  global.AppriseQr = {
    buildAppriseMobileUrl: buildAppriseMobileUrl,
    redactMobileUrl: redactMobileUrl,
    drawQrToCanvas: drawQrToCanvas,
    showPopup: showPopup,
    usesAdminCredentials: usesAdminCredentials,
    adminCredentialsWarning: adminCredentialsWarning,
    passwordNoteHtml: passwordNoteHtml
  };
})(window);
