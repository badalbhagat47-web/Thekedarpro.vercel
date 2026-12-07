"""
Branded HTML Email Templates for Thekedar Pro ERP.
Navy Blue (#08172B) + Electric Blue (#147DFF) identity. All user values HTML-escaped.
"""
import html
from typing import Any, Dict


def _esc(val: Any) -> str:
    return html.escape(str(val or ""), quote=True)


def _wrap_template(title: str, subtitle: str, body_html: str, company_name: str = "THEKEDAR PRO ERP") -> str:
    return f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:24px;background:#f1f5fb;font-family:Inter,Arial,sans-serif;color:#0b1a33;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:600px;margin:0 auto;background:#ffffff;border-radius:18px;overflow:hidden;border:1px solid #dbeafe;box-shadow:0 12px 32px rgba(8,23,43,0.12);">
    <tr>
      <td style="background:linear-gradient(135deg,#08172b 0%,#0f294d 100%);padding:24px 28px;border-bottom:3px solid #147dff;">
        <div style="font-size:11px;font-weight:800;letter-spacing:2px;text-transform:uppercase;color:#38bdf8;">{_esc(company_name)}</div>
        <h1 style="margin:6px 0 4px 0;font-size:20px;line-height:1.3;color:#ffffff;">{_esc(title)}</h1>
        <p style="margin:0;font-size:12px;color:#cbd5e1;">{_esc(subtitle)}</p>
      </td>
    </tr>
    <tr>
      <td style="padding:26px 28px;font-size:14px;line-height:1.6;color:#1e293b;">
        {body_html}
      </td>
    </tr>
    <tr>
      <td style="background:#08172b;padding:16px 28px;color:#94a3b8;font-size:11px;">
        <div><strong>THEKEDAR PRO</strong> — Enterprise Contractor ERP &amp; Workforce Management</div>
        <div style="margin-top:4px;">Automated notification. Do not reply with passwords, OTPs, or secret keys.</div>
      </td>
    </tr>
  </table>
</body>
</html>"""


def render_otp_email(otp_code: str) -> Dict[str, str]:
    body = f"""
      <p>Use the verification code below to verify your email address:</p>
      <div style="margin:18px 0;padding:18px;background:#08172b;border-radius:12px;text-align:center;border:1px solid #147dff;">
        <span style="font-size:30px;font-weight:900;letter-spacing:8px;color:#38bdf8;font-family:monospace;">{_esc(otp_code)}</span>
      </div>
      <p style="font-size:12px;color:#64748b;">Valid for <strong>10 minutes</strong>. Never share this OTP with anyone.</p>
    """
    return {
        "subject": f"{otp_code} is your THEKEDAR PRO Verification Code",
        "html": _wrap_template("Email Verification Code", "Security OTP Confirmation", body),
    }


def render_worker_welcome_email(company: Dict[str, Any], worker: Dict[str, Any], portal_url: str = "") -> Dict[str, str]:
    comp_name = company.get("name") or "Contractor Company"
    emp_code = worker.get("workerId") or worker.get("employee_code") or worker.get("id")
    body = f"""
      <p>Hello <strong>{_esc(worker.get('fullName'))}</strong>,</p>
      <p>Your worker profile has been registered with <strong>{_esc(comp_name)}</strong> on Thekedar Pro.</p>
      <table width="100%" cellpadding="8" style="background:#f8fafc;border-radius:12px;border:1px solid #e2e8f0;font-size:13px;margin:14px 0;">
        <tr><td><strong>Employee Code</strong></td><td>{_esc(emp_code)}</td></tr>
        <tr><td><strong>Role / Dept</strong></td><td>{_esc(worker.get('jobRole', 'Worker'))} / {_esc(worker.get('department', 'General'))}</td></tr>
        <tr><td><strong>Daily Wage</strong></td><td>Rs. {_esc(worker.get('dailyWage', 0))}</td></tr>
      </table>
      <p style="font-size:12px;color:#475569;">Sign in to the Worker Portal using your Employee ID or registered mobile number{f' at {_esc(portal_url)}' if portal_url else ''}. You will be prompted to set a private password on first login.</p>
    """
    return {
        "subject": f"Welcome to {comp_name} — Worker Registration Confirmed",
        "html": _wrap_template("Welcome to THEKEDAR PRO", f"Registered under {comp_name}", body, comp_name),
    }


def render_salary_slip_email(company: Dict[str, Any], worker: Dict[str, Any], salary: Dict[str, Any]) -> Dict[str, str]:
    comp_name = company.get("name") or "THEKEDAR PRO"
    ym = salary.get("monthYear") or ""
    body = f"""
      <p>Dear <strong>{_esc(worker.get('fullName'))}</strong>,</p>
      <p>Your salary statement for <strong>{_esc(ym)}</strong> has been generated. Please find your A4 Salary Slip PDF attached.</p>
      <table width="100%" cellpadding="8" style="background:#f8fafc;border-radius:12px;border:1px solid #e2e8f0;font-size:13px;margin:14px 0;">
        <tr><td><strong>Payable Days</strong></td><td>{_esc(salary.get('payableDays', 0))}</td></tr>
        <tr><td><strong>Gross Salary</strong></td><td>Rs. {float(salary.get('totalGrossSalary', 0)):,.2f}</td></tr>
        <tr><td><strong>Advances Deducted</strong></td><td style="color:#dc2626;">- Rs. {float(salary.get('totalAdvancesDeducted', 0)):,.2f}</td></tr>
        <tr><td><strong>Net Payable Salary</strong></td><td style="color:#059669;font-weight:800;">Rs. {float(salary.get('netSalary', 0)):,.2f}</td></tr>
      </table>
    """
    return {
        "subject": f"Salary Slip for {ym} — {comp_name}",
        "html": _wrap_template(f"Salary Slip ({ym})", "Payroll Statement & PDF Attached", body, comp_name),
    }


def render_gst_invoice_email(company: Dict[str, Any], client: Dict[str, Any], invoice: Dict[str, Any]) -> Dict[str, str]:
    comp_name = company.get("name") or "THEKEDAR PRO"
    inv_no = invoice.get("invoiceNumber") or ""
    body = f"""
      <p>Dear <strong>{_esc(client.get('name', 'Customer'))}</strong>,</p>
      <p>Please find attached GST Tax Invoice <strong>#{_esc(inv_no)}</strong> issued by <strong>{_esc(comp_name)}</strong>.</p>
      <table width="100%" cellpadding="8" style="background:#f8fafc;border-radius:12px;border:1px solid #e2e8f0;font-size:13px;margin:14px 0;">
        <tr><td><strong>Taxable Amount</strong></td><td>Rs. {float(invoice.get('taxableAmount', 0)):,.2f}</td></tr>
        <tr><td><strong>CGST + SGST</strong></td><td>Rs. {float(invoice.get('cgstAmount', 0)) + float(invoice.get('sgstAmount', 0)):,.2f}</td></tr>
        <tr><td><strong>IGST</strong></td><td>Rs. {float(invoice.get('igstAmount', 0)):,.2f}</td></tr>
        <tr><td><strong>Total Payable</strong></td><td style="color:#147dff;font-weight:800;">Rs. {float(invoice.get('totalAmount', 0)):,.2f}</td></tr>
      </table>
    """
    return {
        "subject": f"GST Tax Invoice #{inv_no} from {comp_name}",
        "html": _wrap_template(f"Tax Invoice #{inv_no}", "GST Invoice PDF Attached", body, comp_name),
    }


def render_payment_confirmation_email(company: Dict[str, Any], recipient_name: str, amount: float, mode: str, ref: str = "") -> Dict[str, str]:
    comp_name = company.get("name") or "THEKEDAR PRO"
    body = f"""
      <p>Dear <strong>{_esc(recipient_name)}</strong>,</p>
      <p>A payment of <strong style="color:#059669;">Rs. {float(amount):,.2f}</strong> has been recorded successfully.</p>
      <table width="100%" cellpadding="8" style="background:#f8fafc;border-radius:12px;border:1px solid #e2e8f0;font-size:13px;margin:14px 0;">
        <tr><td><strong>Payment Mode</strong></td><td>{_esc(mode)}</td></tr>
        <tr><td><strong>Reference</strong></td><td>{_esc(ref or 'N/A')}</td></tr>
      </table>
    """
    return {
        "subject": f"Payment Confirmation — Rs. {float(amount):,.2f} ({comp_name})",
        "html": _wrap_template("Payment Confirmation", "Financial Transaction Receipt", body, comp_name),
    }


def render_password_reset_email(recipient_name: str, message: str) -> Dict[str, str]:
    body = f"""
      <p>Hello <strong>{_esc(recipient_name)}</strong>,</p>
      <p>{_esc(message)}</p>
      <p style="font-size:12px;color:#64748b;">If you did not request this password reset, please notify your company administrator immediately.</p>
    """
    return {
        "subject": "Password Reset Notification — THEKEDAR PRO",
        "html": _wrap_template("Security & Password Notice", "Account Access Update", body),
    }


def render_admin_notification_email(company: Dict[str, Any], title: str, message: str, severity: str = "INFO") -> Dict[str, str]:
    comp_name = company.get("name") or "THEKEDAR PRO"
    badge_color = "#dc2626" if severity.upper() == "ERROR" else ("#d97706" if severity.upper() == "WARNING" else "#147dff")
    body = f"""
      <div style="display:inline-block;padding:4px 10px;border-radius:999px;background:{badge_color};color:#fff;font-size:11px;font-weight:800;margin-bottom:12px;">{_esc(severity.upper())}</div>
      <p style="font-size:14px;">{_esc(message)}</p>
    """
    return {
        "subject": f"[{severity.upper()}] {title} — {comp_name}",
        "html": _wrap_template(title, "Thekedar Pro Admin Alert", body, comp_name),
    }
