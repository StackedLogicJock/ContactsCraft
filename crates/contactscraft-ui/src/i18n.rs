//! Localization catalog powered by `storytold/craft-libs`'s `craft-i18n`.

use std::collections::HashMap;

use craft_i18n::catalog::{Entry, parse};

const RAW_EN_TSV: &str = include_str!("../../../locales/en.tsv");

/// Parsed localization catalog with English source fallback (ArtCraft Rule 16).
#[derive(Debug, Clone)]
pub struct Catalog {
    entries: HashMap<(String, String), String>,
    problems: Vec<String>,
}

impl Catalog {
    /// Load and parse the embedded English catalog (`locales/en.tsv`).
    #[must_use]
    pub fn english() -> Self {
        let (rows, problems) = parse(RAW_EN_TSV, 2);
        let mut entries = HashMap::with_capacity(rows.len());
        for Entry {
            context,
            source,
            translation,
        } in rows
        {
            entries.insert((context, source), translation);
        }
        Self { entries, problems }
    }

    /// Look up a translated string keyed on English source text, falling back to `source`.
    #[must_use]
    pub fn tr<'a>(&'a self, source: &'a str) -> &'a str {
        self.tr_ctx("", source)
    }

    /// Look up a translated string with context, falling back to `source`.
    #[must_use]
    pub fn tr_ctx<'a>(&'a self, context: &str, source: &'a str) -> &'a str {
        self.entries
            .get(&(context.to_owned(), source.to_owned()))
            .map_or(source, String::as_str)
    }

    /// Return any parse problems reported by `craft_i18n::catalog::parse`.
    #[must_use]
    pub fn parse_problems(&self) -> &[String] {
        &self.problems
    }
}

impl Default for Catalog {
    fn default() -> Self {
        Self::english()
    }
}
