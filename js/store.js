// Data Store & Authenticated Backend Sync Manager (THEKEDAR PRO v7 - Secure Relational Backend)
const STORE_KEY = 'thekedar_attendance_db_v6';
const SESSION_KEY = 'thekedar_current_user_v6';

class Store {
  constructor() {
    this.data = this.getEmptyStore();
    const user = this.getCurrentUser();
    if (user) {
      const cached = this.loadDataLocal();
      if (cached && cached.companies) {
        this.data = { ...this.getEmptyStore(), ...cached };
      }
      this.syncFromBackend();
    } else {
      // Never retain unauthenticated multi-tenant data in localStorage
      try { localStorage.removeItem(STORE_KEY); } catch (e) {}
    }
  }

  getEmptyStore() {
    return {
      companies: [],
      workers: [],
      codes: [],
      attendance: [],
      advances: [],
      otRequests: [],
      companyAnnouncements: [],
      finalizedMonths: [],
      companyHolidayData: {}
    };
  }

  loadDataLocal() {
    try {
      const raw = localStorage.getItem(STORE_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch (e) {
      return null;
    }
  }

  async syncFromBackend() {
    try {
      const res = await fetch('/api/full-store', { credentials: 'same-origin' });
      if (res.status === 401) {
        this.logoutLocalOnly();
        if (window.appController) {
          window.appController.currentUser = null;
          window.appController.currentView = 'login';
          window.appController.renderHeader();
          window.appController.renderSidebar();
          window.appController.renderCurrentView();
        }
        return false;
      }
      if (res.ok) {
        const backendData = await res.json();
        if (backendData && Array.isArray(backendData.companies)) {
          this.data = {
            ...this.getEmptyStore(),
            ...backendData,
            companyHolidayData: this.data.companyHolidayData || {}
          };
          localStorage.setItem(STORE_KEY, JSON.stringify(this.data));
          if (window.appController) {
            window.appController.renderCurrentView();
          }
          return true;
        }
      }
    } catch (e) {
      console.warn('Backend API unreachable:', e);
    }
    return false;
  }

  saveData() {
    try {
      if (!this.getCurrentUser()) return;
      localStorage.setItem(STORE_KEY, JSON.stringify(this.data));
      fetch('/api/full-store', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify(this.data)
      }).then(async r => {
        if (!r.ok) {
          const err = await r.json().catch(() => ({}));
          if (r.status === 409 && err.message) console.warn('[Sync Conflict]', err.message);
        }
      }).catch(err => console.warn('Backend sync error:', err));
    } catch (e) {
      console.error('Failed to save store data:', e);
    }
  }

  exportBackupJSON() {
    return JSON.stringify(this.data, null, 2);
  }

  importBackupJSON(jsonStr) {
    try {
      const parsed = JSON.parse(jsonStr);
      if (parsed && parsed.companies && Array.isArray(parsed.companies)) {
        this.data = { ...this.getEmptyStore(), ...parsed };
        this.saveData();
        return { success: true, message: 'Data backup imported successfully!' };
      }
      return { success: false, error: 'Invalid backup format.' };
    } catch (e) {
      return { success: false, error: 'Malformed JSON backup file.' };
    }
  }

  getCurrentUser() {
    try {
      const raw = sessionStorage.getItem(SESSION_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch (e) {
      return null;
    }
  }

  setCurrentUser(user) {
    sessionStorage.setItem(SESSION_KEY, JSON.stringify(user));
  }

  logoutLocalOnly() {
    sessionStorage.removeItem(SESSION_KEY);
    try { localStorage.removeItem(STORE_KEY); } catch (e) {}
    this.data = this.getEmptyStore();
  }

  async logout() {
    this.logoutLocalOnly();
    try {
      await fetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin' });
    } catch (e) {}
  }

  // --- SERVER-AUTHORITATIVE AUTHENTICATION (ZERO BACKDOORS) ---
  async authenticate(loginId, password, requestedRole = null) {
    if (!loginId || !password) {
      return { success: false, error: 'Please enter both login ID and password.' };
    }
    try {
      const resp = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({
          loginId: String(loginId).trim(),
          password: String(password),
          roleTab: requestedRole
        })
      });
      const res = await resp.json();
      if (!resp.ok || !res.success || !res.user) {
        return { success: false, error: res.error || 'Authentication failed.' };
      }
      this.setCurrentUser(res.user);
      await this.syncFromBackend();
      return { success: true, user: res.user, isFirstLogin: res.user.isFirstLogin === true };
    } catch (err) {
      return { success: false, error: 'Unable to connect to authentication server. Ensure server is running.' };
    }
  }

  // --- COMPANY REGISTRATION APPEND (USES SERVER-RETURNED RECORD) ---
  appendRegisteredCompany(serverCompany) {
    if (!serverCompany || !serverCompany.id) return;
    if (!this.data.companies.some(c => c.id === serverCompany.id)) {
      this.data.companies.push(serverCompany);
    }
  }

  // --- BRANDING & LETTERHEAD PERSISTENCE ---
  saveCompanyBranding(companyId, brandingObj) {
    const comp = this.data.companies.find(c => c.id === companyId);
    if (!comp) return { success: false, error: 'Company not found' };

    if (brandingObj.name) comp.name = brandingObj.name;
    if (brandingObj.legalName) comp.legalName = brandingObj.legalName;
    if (brandingObj.address) comp.address = brandingObj.address;
    if (brandingObj.mobile) comp.mobile = brandingObj.mobile;
    if (brandingObj.email) comp.email = brandingObj.email;
    if (brandingObj.gstin !== undefined) comp.gstin = brandingObj.gstin;
    if (brandingObj.website !== undefined) comp.website = brandingObj.website;
    if (brandingObj.tagline !== undefined) comp.tagline = brandingObj.tagline;
    if (brandingObj.logoUrl !== undefined) comp.logoUrl = brandingObj.logoUrl;
    if (brandingObj.stampUrl !== undefined) comp.stampUrl = brandingObj.stampUrl;

    this.saveData();
    return { success: true, company: comp };
  }

  getCompanyBranding(companyId) {
    const comp = this.data.companies.find(c => c.id === companyId);
    if (!comp) return null;
    return {
      id: comp.id,
      name: comp.name,
      legalName: comp.legalName || comp.name,
      tradeName: comp.tradeName || comp.name,
      address: comp.address || '',
      mobile: comp.mobile || '',
      email: comp.email || '',
      gstin: comp.gstin || '',
      website: comp.website || '',
      tagline: comp.tagline || '',
      logoUrl: comp.logoUrl || null,
      stampUrl: comp.stampUrl || null,
      ownerName: comp.ownerName || ''
    };
  }

  // --- COMPANY PAID HOLIDAYS & ANNOUNCEMENTS ---
  addCompanyAnnouncement(companyId, announcementInput) {
    if (!this.data.companyAnnouncements) this.data.companyAnnouncements = [];
    const newAnn = {
      id: `ANN-${Date.now()}`,
      companyId: companyId,
      title: announcementInput.title.trim(),
      date: announcementInput.date,
      type: announcementInput.type || 'PAID_HOLIDAY',
      message: announcementInput.message ? announcementInput.message.trim() : '',
      createdAt: new Date().toISOString()
    };
    this.data.companyAnnouncements.push(newAnn);

    if (newAnn.type === 'PAID_HOLIDAY' && newAnn.date) {
      const comp = this.data.companies.find(c => c.id === companyId);
      if (comp) {
        if (!comp.settings) comp.settings = {};
        if (!comp.settings.fixedHolidayDates) comp.settings.fixedHolidayDates = [];
        if (!comp.settings.fixedHolidayDates.includes(newAnn.date)) {
          comp.settings.fixedHolidayDates.push(newAnn.date);
        }
      }
    }
    this.saveData();
    return { success: true, announcement: newAnn };
  }

  updateCompanyAnnouncement(id, announcementInput) {
    if (!this.data.companyAnnouncements) this.data.companyAnnouncements = [];
    const existing = this.data.companyAnnouncements.find(a => a.id === id);
    if (!existing) return { success: false, error: 'Announcement not found' };

    const oldDate = existing.date;
    const oldType = existing.type;

    existing.title = announcementInput.title ? announcementInput.title.trim() : existing.title;
    existing.date = announcementInput.date || existing.date;
    existing.type = announcementInput.type || existing.type;
    existing.message = announcementInput.message !== undefined ? announcementInput.message.trim() : existing.message;
    existing.updatedAt = new Date().toISOString();

    const comp = this.data.companies.find(c => c.id === existing.companyId);
    if (comp && comp.settings && comp.settings.fixedHolidayDates) {
      if (oldType === 'PAID_HOLIDAY' && (oldDate !== existing.date || existing.type !== 'PAID_HOLIDAY')) {
        const stillHasPaid = this.data.companyAnnouncements.some(a => a.companyId === existing.companyId && a.id !== id && a.type === 'PAID_HOLIDAY' && a.date === oldDate);
        if (!stillHasPaid) {
          comp.settings.fixedHolidayDates = comp.settings.fixedHolidayDates.filter(d => d !== oldDate);
        }
      }
      if (existing.type === 'PAID_HOLIDAY' && existing.date && !comp.settings.fixedHolidayDates.includes(existing.date)) {
        comp.settings.fixedHolidayDates.push(existing.date);
      }
    }
    this.saveData();
    return { success: true, announcement: existing };
  }

  deleteCompanyAnnouncement(id) {
    if (!this.data.companyAnnouncements) this.data.companyAnnouncements = [];
    const index = this.data.companyAnnouncements.findIndex(a => a.id === id);
    if (index === -1) return { success: false, error: 'Announcement not found' };

    const target = this.data.companyAnnouncements[index];
    this.data.companyAnnouncements.splice(index, 1);

    if (target.type === 'PAID_HOLIDAY' && target.date) {
      const comp = this.data.companies.find(c => c.id === target.companyId);
      if (comp && comp.settings && comp.settings.fixedHolidayDates) {
        const stillHasPaid = this.data.companyAnnouncements.some(a => a.companyId === target.companyId && a.type === 'PAID_HOLIDAY' && a.date === target.date);
        if (!stillHasPaid) {
          comp.settings.fixedHolidayDates = comp.settings.fixedHolidayDates.filter(d => d !== target.date);
        }
      }
    }
    this.saveData();
    return { success: true };
  }

  getCompanyAnnouncements(companyId) {
    if (!this.data.companyAnnouncements) this.data.companyAnnouncements = [];
    const list = this.data.companyAnnouncements.filter(a => a.companyId === companyId);
    const todayStr = window.TimeService ? window.TimeService.getTodayStr() : new Date().toISOString().substring(0, 10);
    return list.sort((a, b) => {
      const aIsPast = a.date < todayStr;
      const bIsPast = b.date < todayStr;
      if (!aIsPast && bIsPast) return -1;
      if (aIsPast && !bIsPast) return 1;
      return !aIsPast ? a.date.localeCompare(b.date) : b.date.localeCompare(a.date);
    });
  }

  // --- SUPER ADMIN HELPERS ---
  getSuperAdminStats() {
    const companies = this.data.companies || [];
    const workers = this.data.workers || [];

    const totalCompanies = companies.length;
    const totalWorkers = workers.length;
    const activeCompanies = companies.filter(c => c.status !== 'BLOCKED').length;
    const suspendedCompanies = companies.filter(c => c.status === 'BLOCKED').length;

    const activeSubscriptions = companies.filter(c => !c.subscription || c.subscription.status === 'ACTIVE').length;
    const expiredSubscriptions = companies.filter(c => c.subscription && c.subscription.status === 'EXPIRED').length;
    const trialCompanies = companies.filter(c => c.subscription && c.subscription.status === 'TRIAL').length;

    let totalRevenue = 0;
    let pendingPayments = 0;
    companies.forEach(c => {
      const sub = c.subscription || { amount: 4999, paymentStatus: 'PAID' };
      if (sub.paymentStatus === 'PAID') totalRevenue += (sub.amount || 4999);
      else if (sub.paymentStatus === 'PENDING') pendingPayments += (sub.amount || 4999);
    });

    return {
      totalCompanies, totalWorkers, activeCompanies, suspendedCompanies,
      companiesWithSub: activeSubscriptions + trialCompanies,
      companiesWithoutSub: totalCompanies - (activeSubscriptions + trialCompanies),
      activeSubscriptions, expiredSubscriptions, trialCompanies, totalRevenue, pendingPayments
    };
  }

  getSuperAdminCompanyList() {
    return (this.data.companies || []).map(c => {
      const workerCount = (this.data.workers || []).filter(w => w.companyId === c.id).length;
      const sub = c.subscription || {
        plan: 'PRO SaaS', status: 'ACTIVE',
        startDate: c.createdAt ? c.createdAt.substring(0, 10) : '2026-01-01',
        expiryDate: '2026-12-31', amount: 4999, paymentStatus: 'PAID'
      };
      return {
        id: c.id, name: c.name, legalName: c.legalName || c.name,
        gstStatus: c.gstStatus, gstin: c.gstin, ownerName: c.ownerName,
        mobile: c.mobile, email: c.email, createdAt: c.createdAt,
        workerCount, status: c.status || 'ACTIVE', businessType: c.businessType,
        address: c.address, logoUrl: c.logoUrl, stampUrl: c.stampUrl, subscription: sub
      };
    });
  }

  updateCompanySubscription(companyId, subObj) {
    const comp = this.data.companies.find(c => c.id === companyId);
    if (comp) {
      comp.subscription = { ...comp.subscription, ...subObj };
      this.saveData();
      return { success: true, company: comp };
    }
    return { success: false, error: 'Company not found' };
  }

  toggleCompanyStatus(companyId) {
    const company = this.data.companies.find(c => c.id === companyId);
    if (company) {
      company.status = (company.status === 'BLOCKED') ? 'ACTIVE' : 'BLOCKED';
      this.saveData();
      return company.status;
    }
    return null;
  }

  async deleteCompany(companyId) {
    const compIdx = this.data.companies.findIndex(c => c.id === companyId);
    if (compIdx === -1) return { success: false, error: 'Company not found' };
    try {
      const resp = await fetch('/api/admin/delete-company', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ companyId })
      });
      const res = await resp.json();
      if (!resp.ok || !res.success) return { success: false, error: res.error || 'Failed to delete company.' };
      this.data.companies.splice(compIdx, 1);
      this.data.workers = this.data.workers.filter(w => w.companyId !== companyId);
      localStorage.setItem(STORE_KEY, JSON.stringify(this.data));
      return { success: true };
    } catch (err) {
      return { success: false, error: 'Backend request failed.' };
    }
  }

  // --- DATA ISOLATION QUERY METHODS ---
  getCompanyWorkers(companyId, includeInactive = false) {
    return (this.data.workers || []).filter(w => w.companyId === companyId && (includeInactive || w.status !== 'INACTIVE'));
  }

  getCompanyCodes(companyId) {
    return (this.data.codes || []).filter(c => c.companyId === companyId);
  }

  getTodayAttendance(companyId, dateStr) {
    this.autoFinalizeAttendanceForCompany(companyId, dateStr);
    return (this.data.attendance || []).filter(a => a.companyId === companyId && a.date === dateStr);
  }

  getWorkerMonthlyAttendance(workerId, yearMonthStr) {
    const todayStr = window.TimeService ? window.TimeService.getTodayStr() : new Date().toISOString().substring(0, 10);
    const worker = (this.data.workers || []).find(w => w.id === workerId);
    if (worker && yearMonthStr === todayStr.substring(0, 7)) {
      this.autoFinalizeAttendanceForCompany(worker.companyId, todayStr);
    }
    return (this.data.attendance || []).filter(a => a.workerId === workerId && a.date && a.date.startsWith(yearMonthStr));
  }

  getWorkerAdvancesForMonth(workerId, yearMonthStr) {
    return (this.data.advances || []).filter(
      a => a.workerId === workerId && a.date && a.date.startsWith(yearMonthStr) && String(a.status || '').toUpperCase() === 'APPROVED'
    );
  }

  // --- AUTOMATIC CLOSING TIME & AUTO CHECK-OUT LOGIC (IST SAFE, LOCK-AWARE) ---
  autoFinalizeAttendanceForCompany(companyId, dateStr) {
    const ym = String(dateStr || '').substring(0, 7);
    if (this.isMonthFinalized(companyId, ym)) return;

    const company = (this.data.companies || []).find(c => c.id === companyId);
    if (!company) return;
    const closingTime = (company.settings && company.settings.closingTime) || '17:00';

    const todayStr = window.TimeService ? window.TimeService.getTodayStr() : new Date().toISOString().substring(0, 10);
    const nowTimeStr = window.TimeService ? window.TimeService.getCurrentTimeStr() : new Date().toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', hour12: false });

    const isPastClosing = (dateStr < todayStr) || (dateStr === todayStr && nowTimeStr >= closingTime);
    let dirty = false;

    if (isPastClosing) {
      const activeWorkers = (this.data.workers || []).filter(w => w.companyId === companyId && w.status !== 'INACTIVE');
      activeWorkers.forEach(w => {
        const existing = this.data.attendance.find(a => a.workerId === w.id && a.date === dateStr);
        if (existing) {
          if (existing.checkIn && !existing.checkOut) {
            existing.checkOut = closingTime;
            dirty = true;
          }
          if (existing.status === 'PENDING') {
            existing.status = 'ABSENT';
            dirty = true;
          }
        } else {
          this.data.attendance.push({
            id: `ATT-${dateStr}-${w.id}`,
            companyId: companyId,
            workerId: w.id,
            date: dateStr,
            checkIn: null,
            checkOut: null,
            otHours: 0,
            ot_approved: false,
            status: 'ABSENT',
            workLocation: '',
            workNote: 'Auto finalized at closing time'
          });
          dirty = true;
        }
      });
    }

    if (this.data.otRequests && this.data.otRequests.length > 0) {
      this.data.otRequests.forEach(ot => {
        if (ot.companyId === companyId && ot.date === dateStr && ot.status === 'APPROVED') {
          const isOtFinished = (dateStr < todayStr) || (dateStr === todayStr && ot.endTime && nowTimeStr >= ot.endTime);
          if (isOtFinished) {
            ot.status = 'COMPLETED';
            const att = this.data.attendance.find(a => a.workerId === ot.workerId && a.date === dateStr);
            if (att) {
              att.otHours = Number(ot.hours);
              att.ot_approved = true;
              att.otStatus = 'COMPLETED';
            }
            dirty = true;
          }
        }
      });
    }

    if (dirty) {
      this.saveData();
    }
  }

  validateAndSanitizeMobile(rawMobile) {
    if (!rawMobile) return { valid: false, error: 'Please enter a valid 10-digit phone number.' };
    let clean = String(rawMobile).trim().replace(/[\s-]/g, '');
    if (clean.startsWith('+91')) clean = clean.substring(3);
    if (!/^\d{10}$/.test(clean)) {
      return { valid: false, error: 'Mobile number must be exactly 10 digits.' };
    }
    return { valid: true, mobile: clean };
  }

  // --- WORKER CRUD & PASSWORD MANAGEMENT (DEDUPLICATED) ---
  createWorkerProfile(workerProfileObj) {
    const companyId = workerProfileObj.companyId;
    const mobCheck = this.validateAndSanitizeMobile(workerProfileObj.mobile);
    if (!mobCheck.valid) return { success: false, error: mobCheck.error };
    const cleanMobile = mobCheck.mobile;

    const existingMob = this.data.workers.find(w =>
      w.companyId === companyId &&
      w.mobile &&
      String(w.mobile).replace(/\D/g, '').slice(-10) === cleanMobile
    );
    if (existingMob) {
      return { success: false, error: `A worker with mobile number '${cleanMobile}' already exists in your company (${existingMob.fullName}).` };
    }

    const reqEmpCode = workerProfileObj.employeeCode ? workerProfileObj.employeeCode.trim() : null;
    if (reqEmpCode) {
      const existingCode = this.data.workers.find(w =>
        w.companyId === companyId &&
        ((w.workerId && w.workerId.trim().toLowerCase() === reqEmpCode.toLowerCase()) || (w.id && w.id.trim().toLowerCase() === reqEmpCode.toLowerCase()))
      );
      if (existingCode) {
        return { success: false, error: `Employee Code / ID '${reqEmpCode}' already exists in your company.` };
      }
    }

    const todayStr = window.TimeService ? window.TimeService.getTodayStr() : new Date().toISOString().substring(0, 10);
    const workerId = `W-${Date.now()}`;
    const newWorker = {
      id: workerId,
      companyId: companyId,
      fullName: workerProfileObj.fullName ? workerProfileObj.fullName.trim() : 'Worker',
      workerId: reqEmpCode || `EMP-${Math.floor(100 + Math.random() * 900)}`,
      mobile: cleanMobile,
      email: workerProfileObj.email ? workerProfileObj.email.trim().toLowerCase() : `${cleanMobile}@worker.com`,
      _initialPassword: workerProfileObj.password || 'password123',
      isFirstLogin: true,
      address: workerProfileObj.address || 'Site Address',
      joiningDate: workerProfileObj.joiningDate || todayStr,
      jobRole: workerProfileObj.jobRole || 'Electrician',
      department: workerProfileObj.department || 'Electrical',
      unit: workerProfileObj.unit || 'Site A',
      salaryType: workerProfileObj.salaryType || 'DAILY',
      dailyWage: Number(workerProfileObj.dailyWage) || 700,
      otRatePerHour: Number(workerProfileObj.otRatePerHour) || 100,
      documents: workerProfileObj.documents || 'Identity Proof Provided',
      status: 'ACTIVE'
    };

    this.data.workers.push(newWorker);
    this.saveData();
    // Strip transient initial password from memory after sync
    delete newWorker._initialPassword;
    return { success: true, worker: newWorker };
  }

  updateWorkerProfile(workerId, updatedData) {
    const worker = this.data.workers.find(w => w.id === workerId);
    if (!worker) return { success: false, error: 'Worker profile not found.' };

    if (updatedData.mobile !== undefined) {
      const mobCheck = this.validateAndSanitizeMobile(updatedData.mobile);
      if (!mobCheck.valid) return { success: false, error: mobCheck.error };
      const cleanMobile = mobCheck.mobile;

      const dup = this.data.workers.find(w => w.companyId === worker.companyId && w.id !== workerId && w.mobile === cleanMobile);
      if (dup) return { success: false, error: 'A worker with this mobile number already exists in your company.' };
      worker.mobile = cleanMobile;
    }

    if (updatedData.fullName !== undefined) worker.fullName = updatedData.fullName.trim();
    if (updatedData.employeeCode !== undefined) worker.workerId = updatedData.employeeCode.trim();
    if (updatedData.workerId !== undefined) worker.workerId = updatedData.workerId.trim();
    if (updatedData.email !== undefined) worker.email = updatedData.email.trim().toLowerCase();
    if (updatedData.jobRole !== undefined) worker.jobRole = updatedData.jobRole.trim();
    if (updatedData.department !== undefined) worker.department = updatedData.department.trim();
    if (updatedData.unit !== undefined) worker.unit = updatedData.unit.trim();
    if (updatedData.salaryType !== undefined) worker.salaryType = updatedData.salaryType;
    if (updatedData.dailyWage !== undefined) worker.dailyWage = Number(updatedData.dailyWage) || 0;
    if (updatedData.otRatePerHour !== undefined) worker.otRatePerHour = Number(updatedData.otRatePerHour) || 0;
    if (updatedData.address !== undefined) worker.address = updatedData.address.trim();
    if (updatedData.status !== undefined) worker.status = updatedData.status;

    this.saveData();
    return { success: true, worker };
  }

  async deleteWorker(workerId) {
    const index = this.data.workers.findIndex(w => w.id === workerId);
    if (index < 0) return { success: false, error: 'Worker not found.' };
    const companyId = this.data.workers[index].companyId;
    try {
      const resp = await fetch('/api/workers/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ workerId, companyId })
      });
      const res = await resp.json();
      if (!resp.ok || !res.success) return { success: false, error: res.error || 'Delete failed.' };
      this.data.workers.splice(index, 1);
      this.data.advances = this.data.advances.filter(a => a.workerId !== workerId);
      this.data.attendance = this.data.attendance.filter(a => a.workerId !== workerId);
      localStorage.setItem(STORE_KEY, JSON.stringify(this.data));
      return { success: true };
    } catch (e) {
      return { success: false, error: 'Network error deleting worker.' };
    }
  }

  deleteWorkerPermanently(workerId) {
    return this.deleteWorker(workerId);
  }

  deactivateWorker(workerId) {
    const worker = this.data.workers.find(w => w.id === workerId);
    if (!worker) return { success: false, error: 'Worker not found.' };
    worker.status = 'INACTIVE';
    this.saveData();
    return { success: true, worker };
  }

  reactivateWorker(workerId) {
    const worker = this.data.workers.find(w => w.id === workerId);
    if (!worker) return { success: false, error: 'Worker not found.' };
    worker.status = 'ACTIVE';
    this.saveData();
    return { success: true, worker };
  }

  toggleWorkerPending(workerId) {
    const worker = this.data.workers.find(w => w.id === workerId);
    if (!worker) return { success: false, error: 'Worker not found.' };
    worker.status = worker.status === 'PENDING' ? 'ACTIVE' : 'PENDING';
    this.saveData();
    return { success: true, worker };
  }

  async resetWorkerPassword(workerId, newPassword) {
    try {
      const resp = await fetch('/api/workers/reset-password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ workerId, newPassword })
      });
      const res = await resp.json();
      if (resp.ok && res.success) {
        const w = this.data.workers.find(x => x.id === workerId || x.workerId === workerId);
        if (w) w.isFirstLogin = true;
        return { success: true, message: res.message };
      }
      return { success: false, error: res.error || 'Failed to reset password.' };
    } catch (e) {
      return { success: false, error: 'Server error resetting password.' };
    }
  }

  async completeFirstLoginPasswordChange(workerId, newPassword, currentPassword = null) {
    try {
      const resp = await fetch('/api/auth/change-password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ newPassword, currentPassword })
      });
      const res = await resp.json();
      if (resp.ok && res.success) {
        if (res.user) this.setCurrentUser(res.user);
        const w = this.data.workers.find(x => x.id === workerId || x.workerId === workerId);
        if (w) w.isFirstLogin = false;
        return { success: true, user: res.user };
      }
      return { success: false, error: res.error || 'Failed to update password.' };
    } catch (e) {
      return { success: false, error: 'Server error updating password.' };
    }
  }

  generateCodeForWorkerProfile(companyId, workerId, workerName) {
    const company = this.data.companies.find(c => c.id === companyId);
    const prefix = company ? company.name.substring(0, 3).toUpperCase().replace(/[^A-Z]/g, 'RLV') : 'RLV';
    const randPart1 = Math.random().toString(36).substring(2, 6).toUpperCase();
    const randPart2 = Math.random().toString(36).substring(2, 4).toUpperCase();
    const newCodeStr = `${prefix}-${randPart1}-${randPart2}`;

    const newCodeObj = {
      code: newCodeStr,
      companyId: companyId,
      linkedWorkerId: workerId,
      status: 'UNUSED',
      usedByWorkerId: null,
      usedByName: workerName,
      createdAt: new Date().toISOString()
    };

    this.data.codes.unshift(newCodeObj);
    const worker = this.data.workers.find(w => w.id === workerId);
    if (worker) worker.joinedCode = newCodeStr;
    this.saveData();
    return newCodeObj;
  }

  recordAttendance(record) {
    const ym = String(record.date || '').substring(0, 7);
    if (this.isMonthFinalized(record.companyId, ym)) {
      return { success: false, error: `Month ${ym} is finalized and locked. Cannot modify historical attendance.` };
    }
    const existingIndex = this.data.attendance.findIndex(
      a => a.workerId === record.workerId && a.date === record.date
    );
    if (existingIndex >= 0) {
      this.data.attendance[existingIndex] = { ...this.data.attendance[existingIndex], ...record };
    } else {
      this.data.attendance.push(record);
    }
    this.saveData();
    return { success: true };
  }

  requestOvertime(workerId, dateStr, otHours, otReason, startTime = '17:00', endTime = '20:00') {
    if (!this.data.otRequests) this.data.otRequests = [];
    const worker = this.data.workers.find(w => w.id === workerId);
    const companyId = worker ? worker.companyId : '';
    const ym = String(dateStr || '').substring(0, 7);
    if (this.isMonthFinalized(companyId, ym)) {
      return { success: false, error: `Month ${ym} is finalized and locked.` };
    }
    const newReq = {
      id: `OT-${Date.now()}`,
      companyId: companyId,
      workerId: workerId,
      workerName: worker ? worker.fullName : 'Worker',
      date: dateStr,
      hours: Number(otHours),
      startTime: startTime,
      endTime: endTime,
      reason: otReason || 'Extra shift duty',
      status: 'PENDING',
      createdAt: new Date().toISOString()
    };
    this.data.otRequests.unshift(newReq);
    this.saveData();
    return newReq;
  }

  approveOvertime(otId, newStatus = 'APPROVED') {
    if (!this.data.otRequests) return { success: false, error: 'No OT requests' };
    const req = this.data.otRequests.find(r => r.id === otId);
    if (!req) return { success: false, error: 'OT Request not found' };
    if (this.isMonthFinalized(req.companyId, String(req.date || '').substring(0, 7))) {
      return { success: false, error: 'Cannot modify overtime in a finalized payroll month.' };
    }
    req.status = newStatus;
    if (newStatus === 'APPROVED') {
      const existingAtt = this.data.attendance.find(a => a.workerId === req.workerId && a.date === req.date);
      if (existingAtt) {
        existingAtt.otHours = Number(req.hours);
        existingAtt.ot_approved = true;
        existingAtt.otStatus = 'APPROVED';
      } else {
        this.data.attendance.push({
          id: `ATT-${req.date}-${req.workerId}`,
          companyId: req.companyId,
          workerId: req.workerId,
          date: req.date,
          checkIn: '09:00',
          checkOut: '17:00',
          otHours: Number(req.hours),
          ot_approved: true,
          otStatus: 'APPROVED',
          status: 'FULL_DAY',
          workLocation: 'Main Site',
          workNote: `Overtime Approved (${req.startTime} - ${req.endTime})`
        });
      }
    }
    this.saveData();
    return { success: true, request: req };
  }

  markWorkerAbsent(workerId, dateStr) {
    const worker = this.data.workers.find(w => w.id === workerId);
    if (!worker) return { success: false, error: 'Worker not found' };
    if (this.isMonthFinalized(worker.companyId, String(dateStr || '').substring(0, 7))) {
      return { success: false, error: 'Cannot mark absent in a finalized payroll month.' };
    }
    const existingIndex = this.data.attendance.findIndex(a => a.workerId === workerId && a.date === dateStr);
    const record = {
      id: `ATT-${dateStr}-${workerId}`,
      companyId: worker.companyId,
      workerId: workerId,
      date: dateStr,
      checkIn: null,
      checkOut: null,
      otHours: 0,
      ot_approved: false,
      status: 'ABSENT',
      workLocation: '—',
      workNote: 'Marked Absent by Worker'
    };
    if (existingIndex >= 0) this.data.attendance[existingIndex] = record;
    else this.data.attendance.push(record);
    this.saveData();
    return { success: true, record };
  }

  addAdvance(advanceObj) {
    const ym = String(advanceObj.date || '').substring(0, 7);
    if (this.isMonthFinalized(advanceObj.companyId, ym)) {
      return { success: false, error: `Month ${ym} is finalized and locked. Advances cannot be added.` };
    }
    this.data.advances.unshift(advanceObj);
    this.saveData();
    return { success: true };
  }

  updateCompanySettings(companyId, settingsObj) {
    const comp = this.data.companies.find(c => c.id === companyId);
    if (comp) {
      comp.settings = { ...comp.settings, ...settingsObj };
      this.saveData();
    }
  }

  async finalizeMonth(companyId, yearMonthStr, summaryObj) {
    if (this.isMonthFinalized(companyId, yearMonthStr)) {
      return { success: false, error: `Month ${yearMonthStr} is already finalized.` };
    }
    try {
      const resp = await fetch('/api/payroll/finalize', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ companyId, month: yearMonthStr, summary: summaryObj || {} })
      });
      const res = await resp.json();
      if (!resp.ok || !res.success) {
        return { success: false, error: res.error || 'Failed to finalize month.' };
      }
      if (!this.data.finalizedMonths) this.data.finalizedMonths = [];
      this.data.finalizedMonths.push({
        companyId, month: yearMonthStr, closedAt: new Date().toISOString(), summary: summaryObj || {}
      });
      localStorage.setItem(STORE_KEY, JSON.stringify(this.data));
      return { success: true, message: res.message };
    } catch (e) {
      return { success: false, error: 'Network error finalizing month.' };
    }
  }

  isMonthFinalized(companyId, yearMonthStr) {
    if (!this.data.finalizedMonths) return false;
    return this.data.finalizedMonths.some(f => f.companyId === companyId && f.month === yearMonthStr);
  }
}

window.appStore = new Store();
