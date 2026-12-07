//! "When was this opened", said the way a Mac list says it: a time for today,
//! "Yesterday", a day and month this year, the year only when it differs.
//!
//! The server stores UTC (`2026-12-04T10:00:00+00:00`). Showing that string
//! as-is put every row an hour or two off in CET, so the conversion to local
//! time happens here, with the zone offset the system reports.

const MONTHS: [&str; 12] = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
];

/// The row's label for an ISO-8601 timestamp, relative to the current moment
/// in the system's time zone. Anything it cannot read comes back unchanged.
pub fn friendly(raw: &str) -> String {
    let (now, offset) = now_and_offset();
    friendly_at(raw, now, offset)
}

/// The pure half of [`friendly`]: `now` is Unix seconds, `offset` the local
/// zone's distance from UTC in seconds at that moment.
pub fn friendly_at(raw: &str, now: i64, offset: i64) -> String {
    let Some(utc) = parse(raw) else {
        return raw.to_string();
    };
    let local = utc + offset;
    let today = (now + offset).div_euclid(86_400);
    let day = local.div_euclid(86_400);
    let secs = local.rem_euclid(86_400);
    let (y, m, d) = civil(day);
    let (ny, _, _) = civil(today);
    match today - day {
        0 => format!("{:02}:{:02}", secs / 3600, secs % 3600 / 60),
        1 => "Yesterday".to_string(),
        _ if y == ny => format!("{d} {}", MONTHS[(m - 1) as usize]),
        _ => format!("{d} {} {y}", MONTHS[(m - 1) as usize]),
    }
}

/// `YYYY-MM-DDTHH:MM[:SS[.f]][Z|±HH:MM]` → Unix seconds. No zone means UTC,
/// which is what the docstore writes.
fn parse(raw: &str) -> Option<i64> {
    let b = raw.as_bytes();
    if b.len() < 16 || b[4] != b'-' || b[7] != b'-' || !(b[10] == b'T' || b[10] == b' ') {
        return None;
    }
    let num = |r: std::ops::Range<usize>| raw.get(r)?.parse::<i64>().ok();
    let (y, mo, d, h, mi) = (num(0..4)?, num(5..7)?, num(8..10)?, num(11..13)?, num(14..16)?);
    let s = if b.len() >= 19 && b[16] == b':' { num(17..19)? } else { 0 };
    if !(1..=12).contains(&mo) || !(1..=31).contains(&d) || h > 23 || mi > 59 {
        return None;
    }
    // The zone, if any, is the last `Z` or `±HH:MM` after the time.
    let tail = &raw[16..];
    let zone = if tail.ends_with('Z') {
        0
    } else if let Some(i) = tail.rfind(['+', '-']) {
        let z = &tail[i..];
        let sign = if z.starts_with('-') { -1 } else { 1 };
        let zh: i64 = z.get(1..3)?.parse().ok()?;
        let zm: i64 = z.get(4..6).and_then(|v| v.parse().ok()).unwrap_or(0);
        sign * (zh * 3600 + zm * 60)
    } else {
        0
    };
    Some(days_from_civil(y, mo, d) * 86_400 + h * 3600 + mi * 60 + s - zone)
}

/// Howard Hinnant's days-from-civil: proleptic Gregorian date → days since 1970-01-01.
fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = y.div_euclid(400);
    let yoe = y - era * 400;
    let mp = (m + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}

/// The inverse: days since 1970-01-01 → (year, month, day).
fn civil(z: i64) -> (i64, i64, i64) {
    let z = z + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    (if m <= 2 { yoe + era * 400 + 1 } else { yoe + era * 400 }, m, d)
}

fn now_and_offset() -> (i64, i64) {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    let t: libc::time_t = now as libc::time_t;
    // SAFETY: localtime_r writes only into `tm`, which outlives the call.
    let ok = unsafe { !libc::localtime_r(&t, &mut tm).is_null() };
    (now, if ok { tm.tm_gmtoff as i64 } else { 0 })
}

#[cfg(test)]
mod tests {
    use super::*;

    // 2026-12-04 12:00 UTC.
    const NOW: i64 = 1_796_385_600;
    const CET: i64 = 3600;

    #[test]
    fn the_epoch_arithmetic_agrees_with_a_known_moment() {
        assert_eq!(parse("2026-12-04T12:00:00+00:00"), Some(NOW));
        assert_eq!(parse("2026-12-04T13:00:00+01:00"), Some(NOW));
        assert_eq!(parse("2026-12-04T12:00:00Z"), Some(NOW));
        assert_eq!(parse("2026-12-04 12:00"), Some(NOW));
        assert_eq!(civil(days_from_civil(2024, 2, 29)), (2024, 2, 29));
    }

    #[test]
    fn today_is_a_local_time() {
        // 10:00 UTC is 11:00 in Berlin in December.
        assert_eq!(friendly_at("2026-12-04T10:00:00.5+00:00", NOW, CET), "11:00");
    }

    #[test]
    fn the_day_boundary_is_local_not_utc() {
        // 23:30 UTC on the 3rd is 00:30 on the 4th in Berlin: today, not yesterday.
        assert_eq!(friendly_at("2026-12-03T23:30:00+00:00", NOW, CET), "00:30");
    }

    #[test]
    fn yesterday_then_day_and_month_then_the_year() {
        assert_eq!(friendly_at("2026-12-03T09:00:00+00:00", NOW, CET), "Yesterday");
        assert_eq!(friendly_at("2026-11-27T09:00:00+00:00", NOW, CET), "27 Nov");
        assert_eq!(friendly_at("2025-11-27T09:00:00+00:00", NOW, CET), "27 Nov 2025");
    }

    #[test]
    fn what_it_cannot_read_comes_back_unchanged() {
        assert_eq!(friendly_at("", NOW, CET), "");
        assert_eq!(friendly_at("2026-12-01", NOW, CET), "2026-12-01");
        assert_eq!(friendly_at("not a date at all", NOW, CET), "not a date at all");
    }
}
