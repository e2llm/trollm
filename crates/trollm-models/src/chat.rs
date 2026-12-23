//! Text-only rendering of the chat template embedded in a GGUF model.

use anyhow::{bail, Context, Result};
use minijinja::{context, AutoEscape, Environment, Error, ErrorKind, UndefinedBehavior};
use std::time::{SystemTime, UNIX_EPOCH};

// GGUF templates may ask for the current UTC date. Permit only the reference
// date formats and a bounded civil calendar; the template cannot read any
// environment variables, locale, timezone or other host data.
fn format_chat_date(now: SystemTime, pattern: &str) -> Result<String, Error> {
    let invalid = || {
        Error::new(
            ErrorKind::InvalidOperation,
            "unsupported chat template date",
        )
    };
    let mut days = now
        .duration_since(UNIX_EPOCH)
        .map_err(|_| invalid())?
        .as_secs()
        / 86_400;
    let leap = |year: u64| {
        year.is_multiple_of(4) && (!year.is_multiple_of(100) || year.is_multiple_of(400))
    };
    let mut year = 1970;
    while year <= 9999 {
        let length = if leap(year) { 366 } else { 365 };
        if days < length {
            break;
        }
        days -= length;
        year += 1;
    }
    if year > 9999 {
        return Err(invalid());
    }
    let month_lengths = [
        31,
        if leap(year) { 29 } else { 28 },
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ];
    let months = [
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ];
    let mut month = 0;
    for length in month_lengths {
        if days < length {
            break;
        }
        days -= length;
        month += 1;
    }
    let day = days + 1;
    match pattern {
        "%B %d, %Y" => Ok(format!("{} {day:02}, {year:04}", months[month])),
        "%d %b %Y" => Ok(format!("{day:02} {} {year:04}", &months[month][..3])),
        "%Y-%m-%d" => Ok(format!("{year:04}-{:02}-{day:02}", month + 1)),
        _ => Err(Error::new(
            ErrorKind::InvalidOperation,
            "unsupported strftime_now date format",
        )),
    }
}

/// Render the ledger's complete prompt as one user message. Thinking is
/// disabled through the template's own configuration; tool fences stay in the
/// message rather than being translated into model-native tool declarations.
pub fn render_chat(
    template: &str,
    prompt: &str,
    bos_token: &str,
    eos_token: &str,
) -> Result<String> {
    if template.trim().is_empty() {
        bail!("GGUF chat template is missing or empty");
    }
    let mut environment = Environment::new();
    environment.set_auto_escape_callback(|_| AutoEscape::None);
    environment.set_undefined_behavior(UndefinedBehavior::SemiStrict);
    environment.set_fuel(Some(1_000_000));
    environment.set_unknown_method_callback(minijinja_contrib::pycompat::unknown_method_callback);
    environment.add_function(
        "raise_exception",
        |message: String| -> Result<String, Error> {
            Err(Error::new(ErrorKind::InvalidOperation, message))
        },
    );
    // Capture the UTC clock once, so repeated calls in this render agree.
    let now = SystemTime::now();
    environment.add_function("strftime_now", move |pattern: &str| {
        format_chat_date(now, pattern)
    });
    // No template loader or filesystem/network callbacks are registered.
    let compiled = environment
        .template_from_str(template)
        .context("invalid GGUF Jinja chat template")?;
    compiled
        .render(context! {
            messages => [serde_json::json!({"role": "user", "content": prompt})],
            add_generation_prompt => true,
            enable_thinking => false,
            bos_token => bos_token,
            eos_token => eos_token,
            tools => Vec::<serde_json::Value>::new(),
            controls => Vec::<serde_json::Value>::new(),
        })
        .context("failed to render GGUF Jinja chat template")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn granite_dates_are_bounded_utc_and_controls_are_empty() {
        let date = UNIX_EPOCH + std::time::Duration::from_secs(1_709_164_800); // 2024-02-29
        assert_eq!(
            format_chat_date(date, "%B %d, %Y").unwrap(),
            "February 29, 2024"
        );
        assert_eq!(format_chat_date(date, "%d %b %Y").unwrap(), "29 Feb 2024");
        assert_eq!(format_chat_date(date, "%Y-%m-%d").unwrap(), "2024-02-29");
        assert!(format_chat_date(date, "%Q").is_err());
        assert!(
            format_chat_date(UNIX_EPOCH - std::time::Duration::from_secs(1), "%Y-%m-%d").is_err()
        );
        let template = concat!(
            "{{ strftime_now('%B %d, %Y') }}|",
            "{% if 'citations' in controls and documents %}unexpected{% endif %}",
            "{{ messages[0].content }}|{{ strftime_now('%B %d, %Y') }}",
        );
        let rendered = render_chat(template, "hello", "", "").unwrap();
        let fields: Vec<_> = rendered.split('|').collect();
        assert_eq!(fields.len(), 3);
        assert_eq!(fields[0], fields[2]);
        assert_eq!(fields[1], "hello");
        assert!(render_chat("{{ strftime_now('%Q') }}", "hello", "", "").is_err());
    }

    #[test]
    fn renders_non_thinking_reply_and_model_end_tags() {
        let template = "{{ bos_token }}{% for message in messages %}<user>{{ message.content }}</user>{{ eos_token }}{% endfor %}{% if add_generation_prompt %}<assistant>{% if enable_thinking %}<think>{% else %}<think></think>{% endif %}{% endif %}";
        assert_eq!(
            render_chat(template, "hello", "<bos>", "<eos>").unwrap(),
            "<bos><user>hello</user><eos><assistant><think></think>"
        );
    }

    #[test]
    fn prompt_is_data_and_python_string_methods_work() {
        let template = "{{ messages[0].get('content').strip().lstrip('x').rstrip('x') }}";
        assert_eq!(
            render_chat(template, " x{{ 7 * 7 }}x ", "", "").unwrap(),
            "{{ 7 * 7 }}"
        );
    }

    #[test]
    fn invalid_or_unconfigured_templates_fail_explicitly() {
        for template in [
            "",
            "{% if %}",
            "{{ required_configuration }}",
            "{{ raise_exception('unsupported configuration') }}",
        ] {
            assert!(
                render_chat(template, "hello", "", "").is_err(),
                "accepted {template}"
            );
        }
    }

    #[test]
    fn runaway_template_runs_out_of_fuel() {
        let error = render_chat(
            "{% for x in range(2000) %}{% for y in range(2000) %}{{ x }}{% endfor %}{% endfor %}",
            "hello",
            "",
            "",
        )
        .unwrap_err();
        assert_eq!(
            error.downcast_ref::<Error>().unwrap().kind(),
            ErrorKind::OutOfFuel
        );
    }
}
