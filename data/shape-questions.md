# Structural question set (original)

Written from scratch for this project; not derived from any third-party instrument. Machine-readable twin: `shape-features.json`.

Each question is answered once per page by an LLM, forced choice from the options. Types: `choice` (one option), `binary` (yes/no), `ordinal` (options listed low to high), `multi` (any subset). Dimension `writing_style` questions are tagged `style` and EXCLUDED from rarity, so structure stays independent of wording.


## purpose

- `purpose_primary` [choice] What is the page's primary job?  
  options: recruit_clients, explain_offer, build_trust, teach_something, tell_story, other
- `purpose_ask_clarity` [ordinal] How explicit is the requested next step for the reader?  
  options: none, implied, single_explicit, several_explicit
- `purpose_stated_early` [binary] Is the page's purpose stated within the first two paragraphs?  
  options: yes, no
- `purpose_secondary` [binary] Does the page pursue a clear second goal besides the primary one?  
  options: yes, no

## audience

- `audience_specificity` [ordinal] How narrowly is the intended reader defined?  
  options: anyone, broad_group, specific_type, named_situations
- `audience_addressed` [choice] How is the reader addressed?  
  options: not_addressed, second_person_occasional, second_person_pervasive, third_person_groups
- `audience_exclusion` [binary] Does the page say who it is NOT for?  
  options: yes, no
- `audience_prior_knowledge` [ordinal] How much prior knowledge does the page assume?  
  options: none, some, considerable

## structure_flow

- `flow_opening` [choice] What kind of unit opens the page?  
  options: claim_or_thesis, scene_or_anecdote, question, definition_or_overview, offer_or_pitch, list
- `flow_first_example_position` [ordinal] Where does the first concrete example (specific case, person, or situation) appear?  
  options: none, first_third, middle, last_third
- `flow_section_count` [ordinal] How many headed or clearly separated sections does the page have?  
  options: 0-1, 2-3, 4-6, 7+
- `flow_section_size_variation` [ordinal] How are sections sized relative to each other?  
  options: uniform, mild_variation, strong_variation, one_dominant
- `flow_closing` [choice] What kind of unit closes the page?  
  options: call_to_action, summary, open_question, logistics_or_contact, anecdote, no_clear_close
- `flow_digressions` [binary] Does the page contain at least one digression or aside that departs from the main line?  
  options: yes, no
- `flow_repetition` [binary] Does a later section restate or loop back to a point made earlier?  
  options: yes, no

## explanation

- `explain_mode` [choice] What is the dominant mode of explaining things?  
  options: assertion, example_led, analogy_or_metaphor, step_by_step, contrast_or_comparison
- `explain_definitions` [binary] Does the page define or unpack at least one term it introduces?  
  options: yes, no
- `explain_reasoning_shown` [ordinal] How much of the reasoning behind claims is made visible?  
  options: none, a_little, moderate, extensive
- `explain_abstraction_ratio` [ordinal] What is the balance of abstract statements to concrete specifics?  
  options: mostly_abstract, more_abstract, balanced, more_concrete, mostly_concrete

## evidence

- `evidence_kinds` [multi] Which kinds of support for claims appear?  
  options: personal_experience, client_stories, numbers_or_data, named_sources_or_links, credentials, none
- `evidence_quantified` [binary] Does the page give any specific numbers (durations, counts, prices, results)?  
  options: yes, no
- `evidence_limits_admitted` [binary] Does the page admit limits, uncertainty, or things that did not work?  
  options: yes, no
- `evidence_density` [ordinal] How many separate pieces of support are offered overall?  
  options: none, one_or_two, several, many

## voices

- `voices_other` [multi] Whose voices appear besides the author?  
  options: clients_or_students, experts_or_authors_cited, imagined_reader, colleagues, none
- `voices_quotation` [ordinal] How much direct quotation appears?  
  options: none, one, a_few, many
- `voices_author_presence` [ordinal] How present is the author as a character in the page?  
  options: absent, occasional, regular, dominant
- `voices_person` [choice] Which grammatical person carries the page?  
  options: first_singular, first_plural, second, third, mixed

## actionability

- `action_cta_count` [ordinal] How many distinct calls to action appear?  
  options: 0, 1, 2-3, 4+
- `action_cta_position` [multi] Where do calls to action appear?  
  options: top, middle, bottom, none
- `action_steps` [binary] Does the page lay out a sequence of steps the reader can follow?  
  options: yes, no
- `action_prep_required` [binary] Does the page ask the reader to prepare something before engaging?  
  options: yes, no
- `action_friction` [ordinal] How much commitment does the requested action require?  
  options: none, low, medium, high

## commercial_integration

- `comm_price_shown` [choice] How is price or cost handled?  
  options: not_mentioned, hinted, stated_plainly, tiers_or_table
- `comm_offer_blend` [ordinal] How is the offer interwoven with the content?  
  options: no_offer, separate_section_only, woven_in_places, inseparable
- `comm_social_proof` [binary] Is there testimonial-style social proof (praise from others)?  
  options: yes, no
- `comm_scarcity_urgency` [binary] Does the page use scarcity or urgency cues?  
  options: yes, no

## timeliness

- `time_anchoring` [choice] How is the page anchored in time?  
  options: timeless, dated_events, current_trends, personal_timeline
- `time_references` [binary] Does the page reference specific dates, years, or versions?  
  options: yes, no
- `time_update_signals` [binary] Does the page signal that it may change or be updated?  
  options: yes, no

## page_format

- `format_headings` [ordinal] How prominent are headings in organising the page?  
  options: none, few, moderate, dominant
- `format_lists` [ordinal] How much of the page is in bullet or numbered lists?  
  options: none, small, substantial, majority
- `format_paragraph_length` [ordinal] What is the typical paragraph length?  
  options: one_line, short, medium, long
- `format_special_blocks` [multi] Which special blocks appear?  
  options: faq, table, pull_quote, code_or_prompt, callout, none
- `format_length` [ordinal] How long is the page?  
  options: under_300_words, 300-700, 700-1500, over_1500

## writing_style (style, excluded from rarity)

- `style_register` [choice] Which register fits best?  
  options: casual, conversational_professional, formal, literary
- `style_sentence_rhythm` [ordinal] How varied is sentence length?  
  options: monotone, mild, varied, very_varied
- `style_figurative` [ordinal] How much figurative language is used?  
  options: none, little, some, a_lot
- `style_hedging` [ordinal] How hedged are the claims?  
  options: none, little, some, a_lot
