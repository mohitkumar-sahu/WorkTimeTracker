from django.test import TestCase
from django.contrib.auth.models import User
from django.utils import timezone
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from attendance.models import AttendanceRecord, LeaveRecord, UserProfile
from attendance.services import (
    calculate_weekly_summary,
    calculate_monthly_summary,
    get_leave_statistics,
    get_day_schedule_status,
    get_month_schedule_summary,
    format_minutes_to_hm,
    calculate_flexi_recovery_plan,
)


class AttendanceCalculationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='password123')
        # User profile should have default 9h 15m target
        self.assertEqual(self.user.profile.target_hours, 9)
        self.assertEqual(self.user.profile.target_minutes, 15)
        self.assertEqual(self.user.profile.daily_target_minutes, 555)

    def test_daily_attendance_exact_target(self):
        # 09:30 to 18:45 = 9h 15m (555 mins, break is included in shift)
        rec = AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 2),
            login_time=time(9, 30),
            logout_time=time(18, 45)
        )
        self.assertEqual(rec.get_worked_minutes(), 555)
        self.assertEqual(rec.worked_hours_formatted, "9h 15m")
        self.assertEqual(rec.diff_minutes, 0)
        self.assertEqual(rec.status, "EXACT")
        # Expected logout time: 09:30 + 555 min (9h 15m) = 18:45
        self.assertEqual(rec.expected_logout_time, time(18, 45))

    def test_daily_attendance_surplus(self):
        # 09:00 to 18:30 = 9h 30m (570 mins) -> +15 mins surplus
        rec = AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 3),
            login_time=time(9, 0),
            logout_time=time(18, 30)
        )
        self.assertEqual(rec.get_worked_minutes(), 570)
        self.assertEqual(rec.worked_hours_formatted, "9h 30m")
        self.assertEqual(rec.diff_minutes, 15)
        self.assertEqual(rec.diff_formatted, "+15m")
        self.assertEqual(rec.status, "SURPLUS")

    def test_daily_attendance_deficit(self):
        # 09:30 to 17:45 = 8h 15m (495 mins) -> -60 mins deficit
        rec = AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 4),
            login_time=time(9, 30),
            logout_time=time(17, 45)
        )
        self.assertEqual(rec.get_worked_minutes(), 495)
        self.assertEqual(rec.worked_hours_formatted, "8h 15m")
        self.assertEqual(rec.diff_minutes, -60)
        self.assertEqual(rec.diff_formatted, "-1h 00m")
        self.assertEqual(rec.status, "DEFICIT")

    def test_weekly_summary_calculation(self):
        # Mon: 9h 30m (570m, +15m)
        AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 2), # Monday
            login_time=time(9, 0),
            logout_time=time(18, 30)
        )
        # Tue: 9h 00m (540m, -15m)
        AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 3), # Tuesday
            login_time=time(9, 30),
            logout_time=time(18, 30)
        )

        weekly = calculate_weekly_summary(self.user, date(2026, 11, 4))
        self.assertEqual(weekly['days_worked'], 2)
        self.assertEqual(weekly['total_minutes'], 1110)
        self.assertEqual(weekly['avg_minutes'], 555)  # 1110 / 2 = 555 (9h 15m)
        self.assertEqual(weekly['avg_hours_formatted'], "9h 15m")
        self.assertEqual(weekly['diff_minutes'], 0)
        self.assertTrue(weekly['is_surplus'])

    def test_monthly_summary_and_leave_integration(self):
        # Work 2 days in November 2026
        AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 2),
            login_time=time(9, 30),
            logout_time=time(18, 45)  # 555m (9h 15m)
        )
        AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 3),
            login_time=time(9, 30),
            logout_time=time(19, 0)   # 570m (9h 30m, +15m)
        )
        # Record 1 Casual Leave and 1 Half Day Leave
        LeaveRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 5),
            leave_type='CASUAL',
            duration=Decimal('1.0'),
            reason='Family event'
        )
        LeaveRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 6),
            leave_type='HALF_DAY',
            duration=Decimal('0.5'),
            reason='Doctor appointment'
        )

        monthly = calculate_monthly_summary(self.user, 2026, 11)
        self.assertEqual(monthly['days_worked'], 2)
        self.assertEqual(monthly['total_leaves_month'], 1.5)
        self.assertEqual(monthly['total_leaves_year'], 1.5)
        self.assertEqual(monthly['diff_minutes'], 15)  # +15m surplus
        self.assertTrue(monthly['is_surplus'])

        leave_stats = get_leave_statistics(self.user, 2026)
        self.assertEqual(leave_stats['total_days'], 1.5)
        self.assertEqual(leave_stats['breakdown']['CASUAL']['count'], 1.0)
        self.assertEqual(leave_stats['breakdown']['HALF_DAY']['count'], 0.5)

    def test_role_and_work_hours_customization(self):
        # 1. Default should be Developer (9h 15m)
        self.assertEqual(self.user.profile.role, 'DEVELOPER')
        self.assertEqual(self.user.profile.daily_target_formatted, '9h 15m')
        self.assertEqual(self.user.profile.display_role, 'Developer')

        # 2. Update to Tester (9h 00m)
        profile = self.user.profile
        profile.role = 'TESTER'
        profile.target_hours = 9
        profile.target_minutes = 0
        profile.save()
        self.assertEqual(profile.display_role, 'Tester')
        self.assertEqual(profile.daily_target_minutes, 540)
        self.assertEqual(profile.daily_target_formatted, '9h 0m')

        # 3. Update to HR (8h 30m)
        profile.role = 'HR'
        profile.target_hours = 8
        profile.target_minutes = 30
        profile.save()
        self.assertEqual(profile.display_role, 'HR')
        self.assertEqual(profile.daily_target_minutes, 510)
        self.assertEqual(profile.daily_target_formatted, '8h 30m')

        # 4. Update to Custom Role (e.g. DevOps Engineer - 8h 45m)
        profile.role = 'CUSTOM'
        profile.custom_role_title = 'DevOps Engineer'
        profile.target_hours = 8
        profile.target_minutes = 45
        profile.save()
        self.assertEqual(profile.display_role, 'DevOps Engineer')
        self.assertEqual(profile.daily_target_minutes, 525)
        self.assertEqual(profile.daily_target_formatted, '8h 45m')

    def test_startup_weekend_and_saturday_schedule(self):
        # In November 2026:
        # Sunday: Nov 1
        sun_status = get_day_schedule_status(self.user, date(2026, 11, 1))
        self.assertTrue(sun_status['is_sunday'])
        self.assertTrue(sun_status['is_off_day'])
        self.assertEqual(sun_status['label'], 'Sunday Off')

        # 1st Saturday: Nov 7 -> Working Saturday
        sat1_status = get_day_schedule_status(self.user, date(2026, 11, 7))
        self.assertTrue(sat1_status['is_saturday'])
        self.assertFalse(sat1_status['is_off_day'])
        self.assertEqual(sat1_status['label'], '1st Saturday (Working)')

        # 2nd Saturday: Nov 14 -> 2nd Sat Off (Company Off)
        sat2_status = get_day_schedule_status(self.user, date(2026, 11, 14))
        self.assertTrue(sat2_status['is_saturday'])
        self.assertTrue(sat2_status['is_off_day'])
        self.assertEqual(sat2_status['label'], '2nd Saturday Off')

        # 3rd Saturday: Nov 21 -> Working Saturday
        sat3_status = get_day_schedule_status(self.user, date(2026, 11, 21))
        self.assertTrue(sat3_status['is_saturday'])
        self.assertFalse(sat3_status['is_off_day'])

        # 4th Saturday: Nov 28 -> 4th Sat Off (Company Off)
        sat4_status = get_day_schedule_status(self.user, date(2026, 11, 28))
        self.assertTrue(sat4_status['is_saturday'])
        self.assertTrue(sat4_status['is_off_day'])
        self.assertEqual(sat4_status['label'], '4th Saturday Off')

        # Month schedule summary for Nov 2026: 30 days, 5 Sundays, 2 Off Sats, 2 Working Sats, 23 Expected Work Days
        month_summary = get_month_schedule_summary(self.user, 2026, 11)
        self.assertEqual(month_summary['total_days_in_month'], 30)
        self.assertEqual(month_summary['sundays_count'], 5)
        self.assertEqual(month_summary['off_saturdays_count'], 2)
        self.assertEqual(month_summary['working_saturdays_count'], 2)
        self.assertEqual(month_summary['expected_working_days'], 23)

    def test_web_views_render_successfully(self):
        self.client.login(username='testuser', password='password123')

        # 1. Dashboard
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Attendance & Hours Dashboard")
        self.assertContains(res, "9h 15m")

        # 2. History
        res = self.client.get('/history/')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Attendance History & Logs")

        # 3. CSV Export
        res = self.client.get('/history/export-csv/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Content-Type'], 'text/csv')

        # 4. Leaves
        res = self.client.get('/leaves/')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Leave Management & Balance")

        # 5. Profile Settings
        res = self.client.get('/settings/')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Role & Work Time Settings")

        # 6. Quick Mark Leave from Home Page
        res = self.client.post('/quick-mark-leave/', {
            'date': '2026-11-21',
            'leave_type': 'SATURDAY_OFF',
            'duration': '1.0',
            'reason': 'Company announced Saturday Off'
        })
        self.assertEqual(res.status_code, 302)
        leave = LeaveRecord.objects.filter(user=self.user, date=date(2026, 11, 21)).first()
        self.assertIsNotNone(leave)
        self.assertEqual(leave.leave_type, 'SATURDAY_OFF')

        # 7. Quick Cancel Leave from Home Page
        res = self.client.get(f'/quick-cancel-leave/{leave.pk}/')
        self.assertEqual(res.status_code, 302)
        self.assertFalse(LeaveRecord.objects.filter(pk=leave.pk).exists())

    def test_calendar_search_filter_bounded_by_signup_and_current_month(self):
        from unittest.mock import patch
        # Create a user who joined in November 2026
        u = User.objects.create_user(username='newjoiner', password='password123')
        u.date_joined = timezone.make_aware(datetime(2026, 11, 15, 10, 0))
        u.save()
        self.client.login(username='newjoiner', password='password123')

        with patch('django.utils.timezone.localdate', return_value=date(2026, 11, 24)):
            res = self.client.get('/history/')
            self.assertEqual(res.status_code, 200)

            # Context years should only contain 2026
            years = res.context['years']
            self.assertEqual(years, [2026])

            # Context months should only contain November (since user joined in Nov 2026 and current month is Nov 2026)
            months = res.context['months']
            month_numbers = [m[0] for m in months]
            self.assertEqual(month_numbers, [11])  # Only November!
            self.assertNotIn(12, month_numbers)    # No December
            self.assertNotIn(10, month_numbers)    # No October

    def test_profile_settings_username_and_password_reset(self):
        self.client.login(username='testuser', password='password123')
        
        # 1. Check User ID is removed and Username is rendered
        res = self.client.get('/settings/')
        self.assertEqual(res.status_code, 200)
        self.assertNotContains(res, f"User ID: #{self.user.id}")
        self.assertContains(res, "Reset Password")
        self.assertContains(res, self.user.username)

        # 2. Update Username
        res = self.client.post('/settings/', {
            'action': 'update_username',
            'username': 'updated_worker',
        })
        self.assertEqual(res.status_code, 302)
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, 'updated_worker')

        # 3. Change / Reset Password
        res = self.client.post('/settings/', {
            'action': 'change_password',
            'old_password': 'password123',
            'new_password1': 'NewSecretPass123!',
            'new_password2': 'NewSecretPass123!',
        })
        self.assertEqual(res.status_code, 302)
        # Verify new password authenticates
        self.client.logout()
        login_success = self.client.login(username='updated_worker', password='NewSecretPass123!')
        self.assertTrue(login_success)

    def test_mark_festival_paid_leave_from_history(self):
        self.client.login(username='testuser', password='password123')

        # 1. Open History page, check Mark Festival / Paid Leave button exists
        res = self.client.get('/history/')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Mark Festival / Paid Leave")
        self.assertContains(res, "markPaidLeaveModal")

        # 2. Mark a Manager-Announced Paid Leave (e.g. Diwali Festival)
        res = self.client.post('/quick-mark-leave/', {
            'date': '2026-11-12',
            'leave_type': 'PAID',
            'duration': '1.0',
            'reason': 'Diwali Festival (Manager Announced)',
            'next': 'history'
        })
        self.assertEqual(res.status_code, 302)
        self.assertIn('/history/?year=2026&month=11', res.url)

        # 3. Verify LeaveRecord exists in database
        leave = LeaveRecord.objects.filter(user=self.user, date=date(2026, 11, 12)).first()
        self.assertIsNotNone(leave)
        self.assertEqual(leave.leave_type, 'PAID')
        self.assertEqual(leave.reason, 'Diwali Festival (Manager Announced)')

        # 4. Verify History page renders the Paid Festival Leave in banner and table
        res = self.client.get('/history/?year=2026&month=11')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Diwali Festival (Manager Announced)")
        self.assertContains(res, "Paid Festival Leaves & Holidays")

    def test_monthly_salary_setting_and_daily_deduction_calculation(self):
        self.client.login(username='testuser', password='password123')

        # 1. Update Monthly Salary to 46,000 in Settings
        res = self.client.post('/settings/', {
            'action': 'update_profile',
            'role': 'DEVELOPER',
            'target_hours': 9,
            'target_minutes': 15,
            'monthly_salary': '46000.00',
        })
        self.assertEqual(res.status_code, 302)
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.monthly_salary, Decimal('46000.00'))

        # 2. In November 2026: 30 days - 5 Sundays - 2 off Saturdays = 23 working days
        # 1 day salary = 46000 / 23 = 2000.00 / day
        # Daily target is 9h 15m = 9.25 hours
        # Hourly rate = 2000 / 9.25 = ~216.22 / hr
        salary_info = self.user.profile.get_salary_deduction_info(2026, 11)
        self.assertEqual(salary_info['working_days'], 23)
        self.assertEqual(salary_info['per_day_salary'], Decimal('2000.00'))
        self.assertEqual(salary_info['per_hour_salary'], Decimal('216.22'))

        # 3. Monthly summary reflects 1-day rate and hourly rate on settings page
        from unittest.mock import patch
        with patch('django.utils.timezone.localdate', return_value=date(2026, 11, 24)):
            res = self.client.get('/settings/')
            self.assertEqual(res.status_code, 200)
            self.assertContains(res, "1-Day Salary Rate")
            self.assertContains(res, "2000.00")
            self.assertContains(res, "Hourly Deduction Rate")
            self.assertContains(res, "216.22")

        # 4. History page shows salary protection status and removes rate formula badges
        res = self.client.get('/history/?year=2026&month=11')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Salary Protection Status:")
        self.assertNotContains(res, "Day Rate:")
        self.assertNotContains(res, "Hourly Rate:")

    def test_exact_1_hour_missed_salary_deduction(self):
        self.client.login(username='testuser', password='password123')

        # Set user's monthly salary to 46,000 (hourly rate: 216.22)
        self.user.profile.monthly_salary = Decimal('46000.00')
        self.user.profile.save()

        # In November 2026: Working day Nov 2
        # Target is 9h 15m (09:30 to 18:45 = 555 mins)
        # If user logs out 1 hour early at 17:45 (worked 8h 15m = 495 mins -> missed 60 mins / 1 hour)
        AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 2),
            login_time=time(9, 30),
            logout_time=time(17, 45)
        )

        # Calculate monthly summary
        summary = calculate_monthly_summary(self.user, 2026, 11)
        self.assertEqual(summary['diff_minutes'], -60)  # Exactly 1 hour missed!
        self.assertEqual(summary['diff_formatted'], "-1h 00m")
        self.assertEqual(summary['per_hour_salary'], Decimal('216.22'))
        # 1 hour * 216.22 = 216.22 deduction
        self.assertEqual(summary['salary_deduction_deficit'], Decimal('216.22'))
        self.assertEqual(summary['estimated_payable_salary'], Decimal('45783.78'))

        # Check that dashboard renders the hourly cut
        from unittest.mock import patch
        with patch('django.utils.timezone.localdate', return_value=date(2026, 11, 24)):
            res = self.client.get('/')
            self.assertEqual(res.status_code, 200)
            self.assertContains(res, "Hourly Deduction Risk")
            self.assertContains(res, "216.22")
            self.assertContains(res, "Est. Cut:")

        # Check that history logs render the hourly cut in monthly summary and time only in table
        res = self.client.get('/history/?year=2026&month=11')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Hourly Cut: -₹216.22")
        self.assertContains(res, "-1h 00m")
        self.assertNotContains(res, "-₹216.22 cut")

    def test_flexi_recovery_plan_when_leaving_early_today(self):
        # User worked 8h 40m (09:30 to 18:10 = 520 mins) vs 9h 15m (555 mins) -> -35m deficit
        AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 2),  # Monday
            login_time=time(9, 30),
            logout_time=time(18, 10)
        )

        plan = calculate_flexi_recovery_plan(self.user, date(2026, 11, 2))
        self.assertTrue(plan['today_left_early'])
        self.assertEqual(plan['today_deficit_minutes'], 35)
        self.assertEqual(plan['today_deficit_formatted'], "35m")
        # Tomorrow (Tuesday Nov 3): Target = 555 + 35 = 590 minutes = 9h 50m
        self.assertEqual(plan['next_day_target_minutes'], 590)
        self.assertEqual(plan['next_day_target_formatted'], "9h 50m")
        self.assertEqual(plan['next_working_day'], date(2026, 11, 3))
        # Punching in at 09:30 AM means logout at 19:20 (07:20 PM)
        self.assertEqual(plan['next_day_expected_logout_time'], time(19, 20))

    def test_flexi_recovery_plan_ongoing_shift_with_prior_deficit(self):
        # Day 1: User leaves 35 mins early (-35m deficit)
        AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 2),
            login_time=time(9, 30),
            logout_time=time(18, 10)
        )
        # Day 2: User is clocked in at 09:30 AM (ongoing shift)
        AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 3),
            login_time=time(9, 30),
            logout_time=None
        )

        plan = calculate_flexi_recovery_plan(self.user, date(2026, 11, 3))
        self.assertTrue(plan['is_shift_in_progress'])
        self.assertEqual(plan['prior_deficit_minutes'], 35)
        self.assertEqual(plan['standard_logout_time'], time(18, 45))   # 06:45 PM
        self.assertEqual(plan['recovery_logout_time'], time(19, 20))   # 07:20 PM to clear -35m!

    def test_flexi_recovery_plan_ongoing_shift_with_prior_surplus(self):
        # Day 1: User works 9h 45m (+30 mins surplus buffer)
        AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 2),
            login_time=time(9, 30),
            logout_time=time(19, 15)
        )
        # Day 2: User is clocked in at 09:30 AM (ongoing shift)
        AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 3),
            login_time=time(9, 30),
            logout_time=None
        )

        plan = calculate_flexi_recovery_plan(self.user, date(2026, 11, 3))
        self.assertTrue(plan['is_shift_in_progress'])
        self.assertEqual(plan['prior_surplus_minutes'], 30)
        self.assertEqual(plan['standard_logout_time'], time(18, 45))   # 06:45 PM
        # Safe early logout time = 09:30 + (555 - 30) mins = 09:30 + 525 mins = 18:15 (06:15 PM)
        self.assertEqual(plan['safe_early_logout_time'], time(18, 15))

    def test_dashboard_renders_flexi_planner_and_simulator(self):
        self.client.login(username='testuser', password='password123')
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Flexible Hours")
        self.assertContains(res, "Deficit Recovery Planner")
        self.assertContains(res, "Compensatory")
        self.assertContains(res, "Live Calculator")

    def test_quick_mark_leave_range_all_days(self):
        self.client.login(username='testuser', password='password123')
        # Mark 8 days from Nov 9 to Nov 16 without skipping weekends
        res = self.client.post('/quick-mark-leave-range/', {
            'start_date': '2026-11-09',
            'end_date': '2026-11-16',
            'leave_type': 'LEAVE',
            'duration': '1.0',
            'reason': '8 Days Family Vacation',
            'skip_off_days': '0',
            'next': 'history'
        })
        self.assertEqual(res.status_code, 302)
        self.assertIn('/history/?year=2026&month=11', res.url)

        # 8 consecutive records should be created
        leaves = LeaveRecord.objects.filter(
            user=self.user,
            date__range=['2026-11-09', '2026-11-16']
        ).order_by('date')
        self.assertEqual(leaves.count(), 8)
        self.assertEqual(leaves.first().reason, '8 Days Family Vacation')
        self.assertEqual(leaves.last().reason, '8 Days Family Vacation')

    def test_quick_mark_leave_range_skipping_off_days(self):
        self.client.login(username='testuser', password='password123')
        # Nov 9 (Mon) to Nov 16 (Mon) = 8 calendar days
        # Nov 14 is 2nd Saturday (off) and Nov 15 is Sunday (off)
        res = self.client.post('/quick-mark-leave-range/', {
            'start_date': '2026-11-09',
            'end_date': '2026-11-16',
            'leave_type': 'SICK',
            'duration': '1.0',
            'reason': 'Medical Recovery',
            'skip_off_days': '1',
            'next': 'history'
        })
        self.assertEqual(res.status_code, 302)

        # Should skip Sunday Nov 15 and 2nd Saturday Nov 14 (leaving 6 working days)
        leaves = LeaveRecord.objects.filter(
            user=self.user,
            date__range=['2026-11-09', '2026-11-16']
        )
        self.assertEqual(leaves.count(), 6)
        self.assertFalse(LeaveRecord.objects.filter(user=self.user, date=date(2026, 11, 15)).exists())

    def test_history_page_contains_date_range_leave_option(self):
        self.client.login(username='testuser', password='password123')
        res = self.client.get('/history/?year=2026&month=11')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Mark Leave (Date Range)")
        self.assertContains(res, "markDateRangeLeaveModal")
        self.assertContains(res, "From Date")
        self.assertContains(res, "To Date")

    def test_registration_requires_recaptcha(self):
        # Submitting registration without reCAPTCHA fails
        res = self.client.post('/register/', {
            'username': 'newuser1',
            'email': 'newuser1@example.com',
            'password': 'SecurePassword123!',
            'password_confirm': 'SecurePassword123!',
            'g-recaptcha-response': '',
        })
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Please complete the &#x27;I&#x27;m not a robot&#x27; reCAPTCHA verification.")
        self.assertFalse(User.objects.filter(username='newuser1').exists())

    def test_registration_with_otp_verification(self):
        # Step 1: Submit registration details with valid reCAPTCHA
        res = self.client.post('/register/', {
            'username': 'newuser2',
            'email': 'newuser2@example.com',
            'password': 'SecurePassword123!',
            'password_confirm': 'SecurePassword123!',
            'g-recaptcha-response': 'PASSED_TEST_TOKEN',
            'action': 'submit_form',
        })
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Verify Your Email")
        self.assertContains(res, "newuser2@example.com")
        self.assertFalse(User.objects.filter(username='newuser2').exists())

        # Grab generated OTP from session
        pending = self.client.session.get('reg_pending')
        self.assertIsNotNone(pending)
        otp = pending['otp']
        self.assertEqual(len(otp), 6)

        # Step 2a: Submitting incorrect OTP fails
        res_fail = self.client.post('/register/', {
            'action': 'verify_otp',
            'otp': '000000' if otp != '000000' else '111111',
        })
        self.assertEqual(res_fail.status_code, 200)
        self.assertContains(res_fail, "Invalid verification code")
        self.assertFalse(User.objects.filter(username='newuser2').exists())

        # Step 2b: Submitting correct OTP creates user and logs in
        res_ok = self.client.post('/register/', {
            'action': 'verify_otp',
            'otp': otp,
        })
        self.assertEqual(res_ok.status_code, 302)
        self.assertTrue(User.objects.filter(username='newuser2').exists())
        self.assertGreater(self.client.session.get_expiry_age(), 86400)

    def test_login_session_persistent_no_auto_logout(self):
        # Logging in maintains persistent session (no 10-minute timeout)
        res = self.client.post('/login/', {
            'username': 'testuser',
            'password': 'password123',
        })
        self.assertEqual(res.status_code, 302)
        self.assertGreater(self.client.session.get_expiry_age(), 86400)

    def test_standard_logout(self):
        # User logging out is redirected to login without auto-logout warning
        self.client.login(username='testuser', password='password123')
        res = self.client.get('/logout/', follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "You have been logged out.")
        self.assertNotContains(res, "10-Min Session Timeout")

    def test_attendance_form_blocks_sunday(self):
        # Nov 1, 2026 is Sunday
        from .forms import AttendanceForm
        form = AttendanceForm(data={
            'date': '2026-11-01',
            'login_time': '09:30',
            'logout_time': '18:45',
            'notes': 'Attempt to log Sunday'
        }, user=self.user)
        self.assertFalse(form.is_valid())
        self.assertIn("Sunday is completely off for all employees", str(form.errors))

    def test_sunday_leave_form_blocks_sunday(self):
        # Nov 1, 2026 is Sunday
        from .forms import LeaveForm
        form = LeaveForm(data={
            'date': '2026-11-01',
            'leave_type': 'LEAVE',
            'duration': '1.0',
            'reason': 'Sunday Leave'
        }, user=self.user)
        self.assertFalse(form.is_valid())
        self.assertIn("Sunday is already a regular weekly off", str(form.errors))

    def test_sunday_punch_in_blocked_when_sunday(self):
        from unittest.mock import patch
        self.client.login(username='testuser', password='password123')
        # Mock localdate to Sunday Nov 1, 2026
        with patch('django.utils.timezone.localdate', return_value=date(2026, 11, 1)):
            res = self.client.post('/punch-in/', follow=True)
            self.assertEqual(res.status_code, 200)
            self.assertContains(res, "Sunday is completely off for all employees")
            self.assertFalse(AttendanceRecord.objects.filter(user=self.user, date=date(2026, 11, 1)).exists())

    def test_sunday_record_has_zero_target_and_no_deficit(self):
        # Sunday Nov 22, 2026
        sun_rec = AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 22),
            login_time=time(18, 11),
            logout_time=time(18, 11)
        )
        self.assertEqual(sun_rec.target_minutes, 0)
        self.assertEqual(sun_rec.target_formatted, "0h 00m (Off)")
        self.assertEqual(sun_rec.diff_minutes, 0)
        self.assertEqual(sun_rec.status, "WEEKLY_OFF")

    def test_monthly_summary_excludes_sunday_from_net_balance_and_days_worked(self):
        # Mon Nov 23: 9h 21m (+6m)
        AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 23),
            login_time=time(9, 27),
            logout_time=time(18, 48)  # 561m (+6m)
        )
        # Tue Nov 24: 9h 50m (+35m)
        AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 24),
            login_time=time(9, 39),
            logout_time=time(19, 29)  # 590m (+35m)
        )
        # Sunday Nov 22: 0m punch
        AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 22),
            login_time=time(18, 11),
            logout_time=time(18, 11)
        )
        summary = calculate_monthly_summary(self.user, 2026, 11)
        # Sunday should NOT count as a working day and should NOT create deficit
        self.assertEqual(summary['days_worked'], 2)
        self.assertEqual(summary['diff_minutes'], 41)
        self.assertEqual(summary['diff_formatted'], "+41m")

    def test_cleanup_sunday_records_removes_zero_minute_sunday_entries(self):
        from .views import cleanup_sunday_records
        sun_rec = AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 22),
            login_time=time(18, 11),
            logout_time=time(18, 11)
        )
        self.assertTrue(AttendanceRecord.objects.filter(pk=sun_rec.pk).exists())
        cleanup_sunday_records(self.user)
        self.assertFalse(AttendanceRecord.objects.filter(pk=sun_rec.pk).exists())

    def test_default_punch_out_time_in_settings(self):
        self.client.login(username='testuser', password='password123')
        res = self.client.post('/settings/', {
            'action': 'update_profile',
            'role': 'DEVELOPER',
            'custom_role_title': '',
            'target_hours': 9,
            'target_minutes': 15,
            'default_punch_out_time': '18:45',
            'monthly_salary': '50000.00',
        }, follow=True)
        self.assertEqual(res.status_code, 200)
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.default_punch_out_time, time(18, 45))
        self.assertContains(res, "Default Out: 06:45 PM")

        # Clearing default_punch_out_time sets it back to None
        res_clear = self.client.post('/settings/', {
            'action': 'update_profile',
            'role': 'DEVELOPER',
            'custom_role_title': '',
            'target_hours': 9,
            'target_minutes': 15,
            'default_punch_out_time': '',
            'monthly_salary': '50000.00',
        }, follow=True)
        self.assertEqual(res_clear.status_code, 200)
        self.user.profile.refresh_from_db()
        self.assertIsNone(self.user.profile.default_punch_out_time)

    def test_attendance_form_prefills_default_punch_out_time(self):
        from .forms import AttendanceForm
        self.user.profile.default_punch_out_time = time(19, 0)
        self.user.profile.save()

        # New entry should pre-fill logout_time
        new_form = AttendanceForm(user=self.user)
        self.assertEqual(new_form.initial.get('logout_time'), time(19, 0))

        # Editing an ongoing entry without logout_time should keep logout_time None
        ongoing = AttendanceRecord.objects.create(
            user=self.user,
            date=date(2026, 11, 25),
            login_time=time(9, 30),
            logout_time=None
        )
        edit_form = AttendanceForm(instance=ongoing, user=self.user)
        self.assertIsNone(edit_form.initial.get('logout_time'))

    def test_quick_punch_out_with_default_time(self):
        from unittest.mock import patch
        self.client.login(username='testuser', password='password123')
        self.user.profile.default_punch_out_time = time(18, 45)
        self.user.profile.save()

        target_day = date(2026, 11, 25)  # Wednesday
        AttendanceRecord.objects.create(
            user=self.user,
            date=target_day,
            login_time=time(9, 30),
            logout_time=None
        )

        with patch('django.utils.timezone.localdate', return_value=target_day):
            res = self.client.post('/punch-out/', {'use_default': '1'}, follow=True)
            self.assertEqual(res.status_code, 200)
            rec = AttendanceRecord.objects.get(user=self.user, date=target_day)
            self.assertEqual(rec.logout_time, time(18, 45))
            self.assertEqual(rec.diff_minutes, 0)

    def test_auto_punch_out_triggers_when_current_time_exceeds_default(self):
        from unittest.mock import patch
        self.client.login(username='testuser', password='password123')
        self.user.profile.default_punch_out_time = time(18, 45)
        self.user.profile.save()

        target_day = date(2026, 12, 17)  # Thursday
        AttendanceRecord.objects.create(
            user=self.user,
            date=target_day,
            login_time=time(9, 30),
            logout_time=None
        )

        # Before 18:45 (at 18:30): should stay clocked in and provide auto_punch_out_ms
        before_dt = timezone.make_aware(datetime(2026, 12, 17, 18, 30))
        with patch('django.utils.timezone.now', return_value=before_dt):
            res = self.client.get('/')
            self.assertEqual(res.status_code, 200)
            rec = AttendanceRecord.objects.get(user=self.user, date=target_day)
            self.assertIsNone(rec.logout_time)
            self.assertEqual(res.context['auto_punch_out_ms'], 15 * 60 * 1000)

        # After 18:45 (at 19:00): visiting dashboard should auto-apply 18:45
        after_dt = timezone.make_aware(datetime(2026, 12, 17, 19, 0))
        with patch('django.utils.timezone.now', return_value=after_dt):
            res = self.client.get('/')
            self.assertEqual(res.status_code, 200)
            rec = AttendanceRecord.objects.get(user=self.user, date=target_day)
            self.assertEqual(rec.logout_time, time(18, 45))
            self.assertContains(res, "Shift Finished for Today!")

    def test_auto_punch_out_closes_past_open_days_and_skips_late_logins(self):
        from unittest.mock import patch
        self.client.login(username='testuser', password='password123')
        self.user.profile.default_punch_out_time = time(18, 45)
        self.user.profile.save()

        # Yesterday Dec 17 left open from 09:30 AM
        yesterday = date(2026, 12, 17)
        AttendanceRecord.objects.create(
            user=self.user,
            date=yesterday,
            login_time=time(9, 30),
            logout_time=None
        )
        # Today Dec 18 punched in early morning 09:30 AM (not yet 18:45)
        today_d = date(2026, 12, 18)
        AttendanceRecord.objects.create(
            user=self.user,
            date=today_d,
            login_time=time(9, 30),
            logout_time=None
        )

        morning_dt = timezone.make_aware(datetime(2026, 12, 18, 10, 0))
        with patch('django.utils.timezone.now', return_value=morning_dt):
            res = self.client.get('/history/')
            self.assertEqual(res.status_code, 200)
            yest_rec = AttendanceRecord.objects.get(user=self.user, date=yesterday)
            today_rec = AttendanceRecord.objects.get(user=self.user, date=today_d)
            self.assertEqual(yest_rec.logout_time, time(18, 45))
            self.assertIsNone(today_rec.logout_time)

        # Late login (19:15 > 18:45) should NOT be auto-closed to 18:45
        AttendanceRecord.objects.filter(user=self.user, date=today_d).update(login_time=time(19, 15))
        late_dt = timezone.make_aware(datetime(2026, 12, 18, 20, 0))
        with patch('django.utils.timezone.now', return_value=late_dt):
            self.client.get('/')
            late_rec = AttendanceRecord.objects.get(user=self.user, date=today_d)
            self.assertIsNone(late_rec.logout_time)
