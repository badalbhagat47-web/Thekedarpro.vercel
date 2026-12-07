// GSTIN Verification Service Module (Strict Backend Provider Only — Zero Fake Data)
const GST_REGEX = /^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$/;
const VALID_GST_STATE_CODES = {
  '01': 'Jammu & Kashmir', '02': 'Himachal Pradesh', '03': 'Punjab', '04': 'Chandigarh',
  '05': 'Uttarakhand', '06': 'Haryana', '07': 'Delhi', '08': 'Rajasthan',
  '09': 'Uttar Pradesh', '10': 'Bihar', '11': 'Sikkim', '12': 'Arunachal Pradesh',
  '13': 'Nagaland', '14': 'Manipur', '15': 'Mizoram', '16': 'Tripura',
  '17': 'Meghalaya', '18': 'Assam', '19': 'West Bengal', '20': 'Jharkhand',
  '21': 'Odisha', '22': 'Chhattisgarh', '23': 'Madhya Pradesh', '24': 'Gujarat',
  '25': 'Daman & Diu', '26': 'Dadra & Nagar Haveli and Daman & Diu',
  '27': 'Maharashtra', '28': 'Andhra Pradesh (Old)', '29': 'Karnataka',
  '30': 'Goa', '31': 'Lakshadweep', '32': 'Kerala', '33': 'Tamil Nadu',
  '34': 'Puducherry', '35': 'Andaman & Nicobar Islands', '36': 'Telangana',
  '37': 'Andhra Pradesh', '38': 'Ladakh', '97': 'Other Territory', '99': 'Centre Jurisdiction'
};

const GSTVerificationService = {
  computeCheckChar(prefix14) {
    const charset = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ';
    let factor = 1;
    let total = 0;
    for (let i = 0; i < 14; i++) {
      const codePoint = charset.indexOf(prefix14[i]);
      if (codePoint === -1) return null;
      let digit = factor * codePoint;
      factor = factor === 1 ? 2 : 1;
      digit = Math.floor(digit / 36) + (digit % 36);
      total += digit;
    }
    const checkIdx = (36 - (total % 36)) % 36;
    return charset[checkIdx];
  },

  /**
   * Full offline GSTIN validation: length, missing leading zero, format, state code, mod-36 checksum.
   */
  validateDetailed(gstinInput) {
    if (!gstinInput || typeof gstinInput !== 'string') {
      return { valid: false, gstin: '', error: 'GSTIN is required.' };
    }
    const normalized = gstinInput.replace(/\s+/g, '').toUpperCase();

    // Catch 14-char GSTINs missing leading '0' (e.g., 6AALPY8502A2ZO -> 06AALPY8502A2ZO)
    if (normalized.length === 14 && /^[1-9][A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/.test(normalized)) {
      const padded = '0' + normalized;
      const stCode = padded.slice(0, 2);
      const stName = VALID_GST_STATE_CODES[stCode] || stCode;
      const expected = this.computeCheckChar(padded.slice(0, 14));
      if (expected === padded[14]) {
        return {
          valid: false,
          gstin: normalized,
          suggestion: padded,
          error: `GSTIN has 14 characters — missing leading '0' for state code ${stCode} (${stName}). Official GSTIN must be 15 characters (did you mean ${padded}?).`
        };
      }
      return {
        valid: false,
        gstin: normalized,
        error: `GSTIN has 14 characters (expected 15). Single-digit state codes must start with '0' (e.g. 0${normalized[0]} for ${stName}).`
      };
    }

    if (!GST_REGEX.test(normalized)) {
      return {
        valid: false,
        gstin: normalized,
        error: `Invalid GSTIN format (got ${normalized.length} chars). Must be 15 characters: 2-digit State + 10-char PAN + Entity + Z + Checksum (e.g. 06AALPY8502A2ZO or 07ASRPB9910D1ZR).`
      };
    }

    const stateCode = normalized.slice(0, 2);
    const stateName = VALID_GST_STATE_CODES[stateCode];
    if (!stateName) {
      return {
        valid: false,
        gstin: normalized,
        error: `Invalid GSTIN state code '${stateCode}'. First 2 digits must be a valid Indian GST state code (01-38, 97, 99).`
      };
    }

    const expectedChar = this.computeCheckChar(normalized.slice(0, 14));
    if (normalized[14] !== expectedChar) {
      return {
        valid: false,
        gstin: normalized,
        error: `Invalid GSTIN check digit (15th character): got '${normalized[14]}', expected '${expectedChar}'. Check carefully for typos (e.g. letter 'O' vs zero '0').`
      };
    }

    return {
      valid: true,
      gstin: normalized,
      stateCode,
      stateName,
      pan: normalized.slice(2, 12),
      error: null
    };
  },

  validateFormat(gstin) {
    return this.validateDetailed(gstin).valid;
  },

  /**
   * Verifies GSTIN exclusively via backend server (/api/gst/verify).
   * Never fabricates or mocks GST verification results.
   */
  async verifyGSTIN(gstinInput) {
    const check = this.validateDetailed(gstinInput);
    if (!check.valid) {
      return {
        success: false,
        verified: false,
        status: 'INVALID',
        suggestion: check.suggestion || null,
        error: check.error
      };
    }

    try {
      const resp = await fetch('/api/gst/verify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ gstin: check.gstin })
      });
      const data = await resp.json();
      return data;
    } catch (err) {
      return {
        success: false,
        verified: false,
        isApiError: true,
        status: 'ERROR',
        error: 'Unable to reach GST verification backend service.'
      };
    }
  }
};

window.GSTVerificationService = GSTVerificationService;
window.GSTService = GSTVerificationService;
