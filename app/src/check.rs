//! The quick check: what the floating panel shows for a selection. Pure —
//! parsing the server's answer and deciding the verdict — so it is tested
//! without a server, a window or a selection.
//!
//! The numbers come from `POST /api/evaluate` (`pipeline.evaluate`, mode
//! quick): local metrics, no model calls, about a second. Structure, the slow
//! paid percentile, is asked for separately with `POST /api/shape`, only when
//! the person presses the button.

use serde::Deserialize;

/// The editor's own floors (template.html: MIN_RHYTHM_SENTS, MIN_RATE_WORDS,
/// MIN_SHAPE_WORDS). Below them a number is noise, and the editor hides it;
/// the panel must not be more confident than the editor.
pub const MIN_RHYTHM_SENTS: u64 = 5;
pub const MIN_RATE_WORDS: u64 = 150;
pub const MIN_SHAPE_WORDS: u64 = 150;

#[derive(Debug, Clone, Default, Deserialize, PartialEq)]
#[serde(default)]
pub struct Metrics {
    pub words: u64,
    pub sentences: u64,
    pub burstiness_cv: f64,
    pub mtld: f64,
    pub triad_per_1k: f64,
    pub contrast_per_1k: f64,
    pub intensifier_per_1k: f64,
    pub transition_per_1k: f64,
    pub dash_parenthetical_per_1k: f64,
    pub bold_lead_per_1k: f64,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Quick {
    pub lang: String,
    pub metrics: Metrics,
}

/// `/api/shape`'s answer, trimmed to what the panel shows: the median
/// percentile of structural rarity and the range of its passes. Higher reads
/// less like the AI pages in the pool.
#[derive(Debug, Clone, Deserialize, PartialEq)]
pub struct Shape {
    pub pct: f64,
    pub lo: f64,
    pub hi: f64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Lean {
    /// Several tells, together.
    AiLike,
    /// One tell, or numbers on the edge.
    Mixed,
    /// Nothing the metrics can see.
    HumanLike,
    /// Too short to say anything.
    TooShort,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Verdict {
    pub lean: Lean,
    /// One line, for the top of the panel.
    pub headline: String,
    /// The tells that counted, each short enough for one line.
    pub reasons: Vec<String>,
}

/// What the panel is showing.
#[derive(Debug, Clone, PartialEq)]
pub enum CheckState {
    /// Copying the selection and measuring it.
    Measuring,
    Ready {
        text: String,
        quick: Quick,
        shape: ShapeState,
    },
    /// Nothing to measure, or the server refused; the sentence says which.
    Failed(String),
    /// macOS has not let Prose send ⌘C. `granted` turns true while the panel
    /// is up, the moment the person switches Prose on in System Settings.
    NeedsAccess { granted: bool },
}

#[derive(Debug, Clone, PartialEq)]
pub enum ShapeState {
    NotAsked,
    Running,
    Done(Shape),
    Failed(String),
}

pub fn parse_quick(v: &serde_json::Value) -> Result<Quick, String> {
    let metrics: Metrics = serde_json::from_value(v.get("metrics").cloned().unwrap_or_default())
        .map_err(|e| format!("unreadable metrics ({e})"))?;
    let lang = v.get("lang").and_then(|l| l.as_str()).unwrap_or("").to_string();
    Ok(Quick { lang, metrics })
}

pub fn parse_shape(v: &serde_json::Value) -> Result<Shape, String> {
    serde_json::from_value(v.clone()).map_err(|e| format!("unreadable structure answer ({e})"))
}

/// Whether the structure button makes sense: the pool is English, and the
/// editor does not score fewer than 150 words.
pub fn shape_available(q: &Quick) -> Result<(), String> {
    if q.lang != "en" {
        return Err("structure is English only".into());
    }
    if q.metrics.words < MIN_SHAPE_WORDS {
        return Err(format!("structure needs {MIN_SHAPE_WORDS}+ words"));
    }
    Ok(())
}

/// One tell, measured against what human text does. Everything the panel
/// draws for a tell comes from here, so the gauge, the number and the verdict
/// cannot disagree.
#[derive(Debug, Clone, PartialEq)]
pub struct Signal {
    pub name: &'static str,
    /// "63.1" or "0.39", ready to show; "—" when not measured.
    pub value: String,
    /// "/1k" for rates, "cv" for rhythm.
    pub unit: &'static str,
    /// How far toward AI, as a multiple of the human limit: 1.0 is the limit,
    /// 4.9 is "4.9× what human text shows". `None` when the sample is too
    /// small to measure.
    pub ratio: Option<f64>,
    pub fired: bool,
    /// The sentence for the tooltip: where the line is and why.
    pub limit: String,
}

/// The four rates that separate human from AI text in data/pool. Cutoffs are
/// the 90th percentile of its 27 human texts (measured 2026-12-05): above
/// one, a rate is rarer than nine human texts in ten. Intensifiers and MTLD
/// are left out on purpose: in the pool, humans use more intensifiers, and
/// vocabulary range does not separate the groups.
const RATES: [(&str, f64); 4] = [
    ("Three-item lists", 13.0),
    ("“Not X but Y”", 1.6),
    ("Dashes as asides", 6.5),
    ("Stock connectors", 1.8),
];
/// The pipeline's own line for a flat rhythm. Nothing in the pool is this
/// flat (median cv 0.67 human, 0.66 AI), so a text that is stands out.
const FLAT_RHYTHM: f64 = 0.4;

/// Every tell, fired ones first, strongest first.
pub fn signals(m: &Metrics) -> Vec<Signal> {
    let rates_ok = m.words >= MIN_RATE_WORDS;
    let values = [m.triad_per_1k, m.contrast_per_1k, m.dash_parenthetical_per_1k, m.transition_per_1k];
    let mut out: Vec<Signal> = RATES
        .iter()
        .zip(values)
        .map(|((name, cut), v)| Signal {
            name,
            value: if rates_ok { format!("{v:.1}") } else { "—".into() },
            unit: "/1k",
            ratio: rates_ok.then_some(v / cut),
            fired: rates_ok && v > *cut,
            limit: if rates_ok {
                format!("Per 1,000 words. Nine human texts in ten stay at or under {cut}.")
            } else {
                format!("Not measured: rates need {MIN_RATE_WORDS}+ words, this is {}.", m.words)
            },
        })
        .collect();

    let rhythm_ok = m.sentences >= MIN_RHYTHM_SENTS;
    out.push(Signal {
        name: "Even sentence rhythm",
        value: if rhythm_ok { format!("{:.2}", m.burstiness_cv) } else { "—".into() },
        unit: "cv",
        // Lower is more AI-like, so the ratio is inverted: at the limit it
        // is 1.0, and half the variation is 2.0.
        ratio: rhythm_ok.then(|| FLAT_RHYTHM / m.burstiness_cv.max(0.01)),
        fired: rhythm_ok && m.burstiness_cv < FLAT_RHYTHM,
        limit: if rhythm_ok {
            format!("Variation in sentence length. Under {FLAT_RHYTHM} reads uniform, machine-like; human text in the pool sits near 0.67.")
        } else {
            format!("Not measured: rhythm needs {MIN_RHYTHM_SENTS}+ sentences, this has {}.", m.sentences)
        },
    });

    out.sort_by(|a, b| {
        b.fired
            .cmp(&a.fired)
            .then(b.ratio.unwrap_or(-1.0).total_cmp(&a.ratio.unwrap_or(-1.0)))
    });
    out
}

/// The verdict: does this read as AI, and what is the one thing to know?
/// On the pool, 2+ tells catch 32 of 68 AI texts and 4 of 27 human ones.
pub fn verdict(m: &Metrics) -> Verdict {
    let sig = signals(m);
    let measured = sig.iter().filter(|s| s.ratio.is_some()).count();
    let fired: Vec<&Signal> = sig.iter().filter(|s| s.fired).collect();
    let lean = match (measured, fired.len()) {
        (0, _) => Lean::TooShort,
        (_, 0) => Lean::HumanLike,
        (_, 1) => Lean::Mixed,
        _ => Lean::AiLike,
    };
    // The line under the headline says what to conclude, not what the rows
    // below already show.
    let conclusion = match lean {
        Lean::TooShort => format!(
            "Select at least {MIN_RATE_WORDS} words or {MIN_RHYTHM_SENTS} sentences; this is {} words.",
            m.words
        ),
        Lean::HumanLike => "None of the tells fire. About 1 AI text in 4 shows none either; structure catches more.".into(),
        Lean::Mixed => format!(
            "{}: {}. One tell on its own is common in human writing too.",
            fired[0].name,
            times(fired[0])
        ),
        Lean::AiLike => format!(
            "{} of {measured} tells fire. Strongest: {}, {}.",
            fired.len(),
            fired[0].name.to_lowercase(),
            times(fired[0])
        ),
    };
    Verdict {
        headline: headline(lean, m),
        lean,
        reasons: vec![conclusion],
    }
}

/// "4.9× the human limit", or "just past the human limit" under 1.1×,
/// where a multiple would read as "not really".
pub fn times(s: &Signal) -> String {
    match s.ratio {
        Some(r) if r >= 1.1 => format!("{r:.1}× the human limit"),
        Some(_) => "just past the human limit".into(),
        None => "not measured".into(),
    }
}

fn headline(lean: Lean, m: &Metrics) -> String {
    let _ = m;
    match lean {
        Lean::AiLike => "Reads AI-like".into(),
        Lean::Mixed => "One AI tell".into(),
        Lean::HumanLike => "No surface AI tells".into(),
        Lean::TooShort => "Too short to judge".into(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample() -> serde_json::Value {
        serde_json::json!({
            "lang": "en", "mode": "quick",
            "metrics": {"words": 104, "sentences": 12, "sent_len_mean": 8.7, "burstiness_cv": 0.42,
                        "mtld": 33.0, "triad_per_1k": 0.0, "contrast_per_1k": 0.0,
                        "intensifier_per_1k": 0.0, "transition_per_1k": 38.46,
                        "dash_parenthetical_per_1k": 38.46, "bold_lead_per_1k": 0.0}
        })
    }

    #[test]
    fn the_servers_answer_parses() {
        let q = parse_quick(&sample()).unwrap();
        assert_eq!(q.lang, "en");
        assert_eq!(q.metrics.words, 104);
        assert_eq!(q.metrics.transition_per_1k, 38.46);
    }

    #[test]
    fn rates_under_the_word_floor_are_not_measured() {
        let q = parse_quick(&sample()).unwrap();
        let sig = signals(&q.metrics);
        let triads = sig.iter().find(|s| s.name == "Three-item lists").unwrap();
        assert_eq!(triads.value, "—", "104 words is under {MIN_RATE_WORDS}");
        assert_eq!(triads.ratio, None);
        let rhythm = sig.iter().find(|s| s.unit == "cv").unwrap();
        assert_eq!(rhythm.value, "0.42", "12 sentences is enough for rhythm");
    }

    #[test]
    fn fired_tells_come_first_strongest_first() {
        let m = Metrics { words: 600, sentences: 30, burstiness_cv: 0.7, triad_per_1k: 26.0, dash_parenthetical_per_1k: 13.0, ..Default::default() };
        let sig = signals(&m);
        assert_eq!(sig[0].name, "Three-item lists");
        assert!((sig[0].ratio.unwrap() - 2.0).abs() < 1e-9);
        assert!(sig[0].fired && sig[1].fired && !sig[2].fired);
        let v = verdict(&m);
        assert_eq!(v.lean, Lean::AiLike);
        assert!(v.reasons[0].contains("2.0× the human limit"), "{}", v.reasons[0]);
    }

    #[test]
    fn structure_is_offered_only_for_long_english() {
        let mut q = parse_quick(&sample()).unwrap();
        assert!(shape_available(&q).unwrap_err().contains("150"));
        q.metrics.words = 400;
        assert!(shape_available(&q).is_ok());
        q.lang = "ru".into();
        assert!(shape_available(&q).unwrap_err().contains("English"));
    }

    #[test]
    fn a_two_line_selection_is_too_short() {
        let m = Metrics { words: 20, sentences: 2, burstiness_cv: 0.1, ..Default::default() };
        assert_eq!(verdict(&m).lean, Lean::TooShort);
    }

    #[test]
    fn uniform_rhythm_and_heavy_connectors_read_ai_like() {
        let m = Metrics {
            words: 600,
            sentences: 30,
            burstiness_cv: 0.25,
            transition_per_1k: 12.0,
            dash_parenthetical_per_1k: 9.0,
            triad_per_1k: 6.0,
            mtld: 70.0,
            ..Default::default()
        };
        let v = verdict(&m);
        assert_eq!(v.lean, Lean::AiLike);
        assert!(!v.reasons.is_empty());
    }

    #[test]
    fn varied_clean_prose_reads_human() {
        let m = Metrics { words: 600, sentences: 30, burstiness_cv: 0.7, mtld: 90.0, ..Default::default() };
        assert_eq!(verdict(&m).lean, Lean::HumanLike);
    }
}
