// Salary Calculation Engine Module (Supports DAILY, MONTHLY, HOURLY + Approved Advances Only)
const SalaryEngine = {
  _roundMoney(val) {
    return Math.round((Number(val) || 0) * 100 + 1e-6) / 100;
  },

  _getShiftHours(companySettings) {
    try {
      const start = companySettings.fullDayStart || '09:00';
      const end = companySettings.fullDayEnd || companySettings.closingTime || '17:00';
      const [sh, sm] = start.split(':').map(Number);
      const [eh, em] = end.split(':').map(Number);
      const diff = (eh * 60 + em) - (sh * 60 + sm);
      if (diff > 0) return Math.round((diff / 60) * 100) / 100;
    } catch (e) {}
    return 8;
  },

  /**
   * Calculates monthly salary details for a worker
   */
  calculateMonthlySalary(worker, company, attendanceList, advancesList, yearMonthStr, options = {}) {
    const [year, month] = yearMonthStr.split('-').map(Number);
    const totalMonthDays = new Date(year, month, 0).getDate();

    const companySettings = (company && company.settings) ? company.settings : {
      fixedHolidaysCount: 4,
      fixedHolidayDates: [],
      defaultDailyWage: 700,
      defaultOtRate: 100,
      closingTime: '17:00'
    };

    const salaryType = String(worker.salaryType || 'DAILY').toUpperCase();
    const baseWage = Number(worker.dailyWage) || companySettings.defaultDailyWage || 700;
    const otRatePerHour = (worker.otRatePerHour !== undefined && worker.otRatePerHour !== null)
      ? Number(worker.otRatePerHour)
      : (companySettings.defaultOtRate || 100);

    let dailyWage = baseWage;
    if (salaryType === 'MONTHLY') {
      const monthlyRate = Number(worker.monthlySalary) || baseWage;
      dailyWage = this._roundMoney(monthlyRate / totalMonthDays);
    } else if (salaryType === 'HOURLY') {
      const shiftHrs = this._getShiftHours(companySettings);
      const hourlyRate = Number(worker.hourlyRate) || baseWage;
      dailyWage = this._roundMoney(hourlyRate * shiftHrs);
    }
    const halfDayWage = this._roundMoney(dailyWage / 2);

    const fixedHolidaysSet = new Set(companySettings.fixedHolidayDates || []);
    const paidLeaveSet = new Set(options.paidLeaveDates || []);

    let fullDaysCount = 0;
    let halfDaysCount = 0;
    let absentDaysCount = 0;
    let pendingDaysCount = 0;
    let companyHolidaysObserved = 0;
    let paidLeaveDays = 0;
    let totalOtHoursMonth = 0;

    const logsByDate = {};
    (attendanceList || []).forEach(log => {
      if (log && log.date) logsByDate[log.date] = log;
    });

    const todayStr = options.todayStr || (window.TimeService ? window.TimeService.getTodayStr() : new Date().toISOString().substring(0, 10));
    const closingTime = companySettings.closingTime || '17:00';
    const nowTimeStr = options.nowTimeStr || (window.TimeService ? window.TimeService.getCurrentTimeStr() : new Date().toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', hour12: false }));
    const isPastClosing = nowTimeStr >= closingTime;

    for (let day = 1; day <= totalMonthDays; day++) {
      const dayStr = `${yearMonthStr}-${String(day).padStart(2, '0')}`;
      const isCompanyHoliday = fixedHolidaysSet.has(dayStr) ||
        (window.HolidayService && window.HolidayService.isCompanyPaidHoliday(company ? company.id : null, dayStr));
      const log = logsByDate[dayStr];

      // Only approved OT hours count toward payroll
      if (log && log.otHours && log.ot_approved !== false) {
        totalOtHoursMonth += Number(log.otHours) || 0;
      }

      if (isCompanyHoliday) {
        if (log && (log.status === 'PRESENT' || log.status === 'FULL_DAY')) {
          fullDaysCount++;
        } else if (log && log.status === 'HALF_DAY') {
          halfDaysCount++;
        } else {
          companyHolidaysObserved++;
        }
      } else if (paidLeaveSet.has(dayStr) || (log && log.status === 'PAID_LEAVE')) {
        if (log && (log.status === 'PRESENT' || log.status === 'FULL_DAY')) {
          fullDaysCount++;
        } else if (log && log.status === 'HALF_DAY') {
          halfDaysCount++;
        } else {
          paidLeaveDays++;
        }
      } else {
        if (log) {
          if (log.status === 'PRESENT' || log.status === 'FULL_DAY') {
            fullDaysCount++;
          } else if (log.status === 'HALF_DAY') {
            halfDaysCount++;
          } else if (log.status === 'ABSENT') {
            absentDaysCount++;
          } else if (log.status === 'PENDING') {
            if (dayStr < todayStr || (dayStr === todayStr && isPastClosing)) {
              absentDaysCount++;
            } else {
              pendingDaysCount++;
            }
          }
        } else {
          if (dayStr < todayStr || (dayStr === todayStr && isPastClosing)) {
            absentDaysCount++;
          } else if (dayStr === todayStr && !isPastClosing) {
            pendingDaysCount++;
          }
        }
      }
    }

    const fullDaySalary = this._roundMoney(fullDaysCount * dailyWage);
    const halfDaySalary = this._roundMoney(halfDaysCount * halfDayWage);
    const holidayPaidSalary = this._roundMoney(companyHolidaysObserved * dailyWage);
    const paidLeaveSalary = this._roundMoney(paidLeaveDays * dailyWage);
    const baseGrossSalary = this._roundMoney(fullDaySalary + halfDaySalary + holidayPaidSalary + paidLeaveSalary);

    const totalOtPay = this._roundMoney(totalOtHoursMonth * otRatePerHour);
    const bonusAmount = this._roundMoney(Math.max(0, Number(options.bonusAmount) || 0));
    const otherDeductions = this._roundMoney(Math.max(0, Number(options.otherDeductions) || 0));
    const totalGrossSalary = this._roundMoney(baseGrossSalary + totalOtPay + bonusAmount);

    // STRICT: Only APPROVED advances with positive amount/outstandingAmount are deducted
    const totalAdvancesDeducted = this._roundMoney((advancesList || []).reduce((sum, adv) => {
      if (!adv || String(adv.status || '').toUpperCase() !== 'APPROVED') return sum;
      const amt = adv.outstandingAmount !== undefined && adv.outstandingAmount !== null
        ? Number(adv.outstandingAmount)
        : Number(adv.amount);
      return sum + (amt > 0 ? amt : 0);
    }, 0));

    const netSalary = this._roundMoney(Math.max(0, totalGrossSalary - totalAdvancesDeducted - otherDeductions));
    const payableDays = Math.round((fullDaysCount + (halfDaysCount * 0.5) + companyHolidaysObserved + paidLeaveDays) * 100) / 100;

    return {
      workerId: worker.id,
      workerName: worker.fullName,
      employeeCode: worker.workerId || worker.id,
      salaryType: salaryType,
      baseWage: baseWage,
      dailyWage: dailyWage,
      halfDayWage: halfDayWage,
      otRatePerHour: otRatePerHour,
      monthYear: yearMonthStr,
      totalMonthDays: totalMonthDays,
      fullDaysCount: fullDaysCount,
      halfDaysCount: halfDaysCount,
      absentDaysCount: absentDaysCount,
      pendingDaysCount: pendingDaysCount,
      companyFixedHolidays: companyHolidaysObserved,
      paidLeaveDays: paidLeaveDays,
      payableDays: payableDays,
      fullDaySalary: fullDaySalary,
      halfDaySalary: halfDaySalary,
      holidayPaidSalary: holidayPaidSalary,
      paidLeaveSalary: paidLeaveSalary,
      baseGrossSalary: baseGrossSalary,
      totalOtHoursMonth: Math.round(totalOtHoursMonth * 100) / 100,
      totalOtPay: totalOtPay,
      bonusAmount: bonusAmount,
      totalGrossSalary: totalGrossSalary,
      totalAdvancesDeducted: totalAdvancesDeducted,
      otherDeductions: otherDeductions,
      netSalary: netSalary,
      formulaExplanation: `Type: ${salaryType} | Full: ${fullDaysCount} (₹${fullDaySalary}) + Half: ${halfDaysCount} (₹${halfDaySalary}) + Holidays: ${companyHolidaysObserved} (₹${holidayPaidSalary}) + OT (₹${totalOtPay}) - Approved Advances (₹${totalAdvancesDeducted}) = ₹${netSalary}.`
    };
  },

  calculateSalaryForWorker(companyId, workerId, yearMonthStr) {
    if (!window.appStore || !window.appStore.data) {
      return { payableDays: 0, netSalary: 0, totalGrossSalary: 0, totalAdvancesDeducted: 0 };
    }
    const store = window.appStore;
    const worker = (store.data.workers || []).find(w => String(w.id) === String(workerId) || String(w.workerId) === String(workerId));
    const company = (store.data.companies || []).find(c => c.id === companyId) || (store.data.companies || [])[0];

    if (!worker) {
      return {
        workerId: workerId,
        workerName: 'Unknown Worker',
        employeeCode: workerId,
        dailyWage: 0,
        payableDays: 0,
        netSalary: 0,
        totalGrossSalary: 0,
        totalAdvancesDeducted: 0
      };
    }

    const monthStr = yearMonthStr || (window.TimeService ? window.TimeService.getCurrentYearMonth() : new Date().toISOString().substring(0, 7));
    const attendanceLogs = (store.data.attendance || []).filter(l =>
      (String(l.workerId) === String(worker.id) || String(l.workerId) === String(worker.workerId)) &&
      l.date && l.date.startsWith(monthStr)
    );

    // Synchronized: ONLY APPROVED advances for the month
    const advancesList = (store.data.advances || []).filter(a =>
      (String(a.workerId) === String(worker.id) || String(a.workerId) === String(worker.workerId)) &&
      a.date && a.date.startsWith(monthStr) &&
      String(a.status || '').toUpperCase() === 'APPROVED'
    );

    return this.calculateMonthlySalary(worker, company, attendanceLogs, advancesList, monthStr);
  }
};

window.SalaryEngine = SalaryEngine;
