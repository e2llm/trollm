#[cfg(any(feature = "bitnet", test))]
use anyhow::{bail, Result};

#[cfg(any(feature = "bitnet", test))]
use crate::GenerateRequest;

pub const BITNET_SHA256: &str = "4221b252fdd5fd25e15847adfeb5ee88886506ba50b8a34548374492884c2162";
pub const BITNET_BYTES: u64 = 1_187_801_280;
pub const BITNET_MAX_CTX: u32 = 4096;
pub const BITNET_CHAT_TEMPLATE: &str = r#"{% set loop_messages = messages %}{% for message in loop_messages %}{% set content = message['role'] | capitalize + ': '+ message['content'] | trim + '<|eot_id|>' %}{{ content }}{% endfor %}{% if add_generation_prompt %}{{ 'Assistant: ' }}{% endif %}"#;

#[cfg(any(feature = "bitnet", test))]
pub(crate) fn ensure_prose(request: &GenerateRequest) -> Result<()> {
    if request.grammar_gbnf.is_some() {
        bail!("BitNet is currently prose-only; use it for a reasoner task without coder grammar");
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(feature = "chat-template")]
    #[test]
    fn template_renders_one_bounded_user_message() {
        assert_eq!(
            crate::chat::render_chat(BITNET_CHAT_TEMPLATE, " hello ", "<bos>", "<eos>").unwrap(),
            "User: hello<|eot_id|>Assistant: "
        );
    }

    #[test]
    fn coder_grammar_is_rejected_without_native_inference() {
        let request = GenerateRequest {
            prompt: "select a tool".into(),
            grammar_gbnf: Some("root ::= \"tool\"".into()),
            max_tokens: 16,
            max_duration: None,
            stop: vec![],
        };
        assert!(ensure_prose(&request).is_err());
    }
}
