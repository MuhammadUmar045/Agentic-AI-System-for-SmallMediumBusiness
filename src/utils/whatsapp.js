/**
 * WhatsApp Click-to-Chat helper (no API / OAuth / webhook integration).
 * Formats official `https://wa.me/PHONE_NUMBER?text=URL_ENCODED_MESSAGE` links
 * so the user can review and manually send the prefilled draft in WhatsApp.
 */

export function normalizeWhatsAppPhone(rawPhone, defaultCountryCode = "92") {
  const input = String(rawPhone || "").trim();
  if (!input) {
    return {
      valid: false,
      digits: "",
      error: "Please enter a recipient phone number with country code (e.g. 923001234567).",
    };
  }

  let digits = input.replace(/\D/g, "");

  // Strip international 00 prefix (e.g. 00923001234567 -> 923001234567)
  if (digits.startsWith("00")) {
    digits = digits.slice(2);
  } else if (digits.startsWith("0") && defaultCountryCode) {
    // Convert local leading-0 number (e.g. 03001234567) using default country code
    digits = `${defaultCountryCode}${digits.slice(1)}`;
  }

  // E.164 international numbers are 8 to 15 digits (typically 10-15 with country code)
  if (digits.length < 10 || digits.length > 15 || /^0+$/.test(digits)) {
    return {
      valid: false,
      digits,
      error:
        "Invalid phone number. Include the country code with 10-15 digits (e.g. 923001234567).",
    };
  }

  return { valid: true, digits, error: "" };
}

export function buildWhatsAppUrl(rawPhone, message, defaultCountryCode = "92") {
  const phoneCheck = normalizeWhatsAppPhone(rawPhone, defaultCountryCode);
  if (!phoneCheck.valid) {
    return { ok: false, url: "", digits: phoneCheck.digits, error: phoneCheck.error };
  }

  const text = String(message || "").trim();
  if (!text) {
    return {
      ok: false,
      url: "",
      digits: phoneCheck.digits,
      error: "Please enter a message before opening WhatsApp.",
    };
  }

  const url = `https://wa.me/${phoneCheck.digits}?text=${encodeURIComponent(text)}`;
  return { ok: true, url, digits: phoneCheck.digits, error: "" };
}

export function openWhatsAppChat(rawPhone, message, showToast) {
  const result = buildWhatsAppUrl(rawPhone, message);
  if (!result.ok) {
    if (typeof showToast === "function") {
      showToast(result.error, "error");
    }
    return false;
  }

  window.open(result.url, "_blank", "noopener,noreferrer");
  return true;
}
