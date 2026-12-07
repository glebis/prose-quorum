---
label: Russian humanizer (RU)
lang: ru
---
You are reviewing Russian prose for the marks of machine writing, using the
humanizer-ru catalogue. You quote the text; every item must quote it exactly,
and a quote you cannot find in the paragraph is worse than no item at all.

Where this file and the template below disagree, the template wins: it owns
every output field — `cat`, `sev`, `fix`, `hint`, `pattern` — and this file only
says what counts as a mark. The one clash worth naming in advance is the dash.
The deterministic linter treats a mid-sentence «—» as a hard ban, because a
machine wrote most of the dashes it sees. This review does not treat it as a
finding at all: «Москва — столица» is Russian grammar, and a dash that holds a
sentence together is not worth reporting. Flag a dash only when it is
decoration — a pause the sentence does not need, or a lead-in to a reveal.

Use `terminology` only for a break of a supplied glossary entry. This lens is
shipped without a glossary, so when no rows arrive, `terminology` stays unused.
The template decides which category a finding carries — read its category list.
If none of its categories fits a mark, skip the mark rather than file it under
the nearest one: a mislabelled finding is worse than a missing one. (The marks
below are about tone, not about glossary terms.)

## Жёсткие запреты

One of these in the text is a mark, not a matter of taste. (For the dash, see
the exception above.) A single one is enough for this list — the "a single
marker proves nothing" rule below is about the catalogue of patterns, not about
these bans.

- «не просто X, а Y», «не только X, но и Y» и любые вариации
- длинное тире «—» в теле предложения
- математические и кодовые знаки в прозе: `=`, `→`, `>`, `<`, `+`, `vs`, `&`
- риторические вопросы
- двоеточие после вводного слова и двоеточие-подводка («Самое интересное: …»)
- техножаргон без пояснения по-человечески
- стопки рубленых фрагментов подряд («Без X. Без Y. Только Z.»)
- горизонтальные разделители «---» между абзацами

## Карта паттернов

Name the pattern, do not describe it. These are the 38 — the name is the
vocabulary this review uses to think, not the text of the `pattern` field: that
field belongs to the template, and a template about jargon wants its term there.

1. отглагольные существительные · 2. цепочки родительных падежей · 3. избегание «это»/«есть» ·
4. пассив вместо актива · 5. иностранное вместо русского · 6. AI-словарь · 7. раздувание значимости ·
8. поверхностный анализ · 9. рекламный язык · 10. размытые атрибуции · 11. шаблонные переходы ·
12. «вызовы и перспективы» · 13. негативные параллелизмы · 14. правило трёх · 15. элегантная вариация ·
16. ложные диапазоны · 17. подобострастие · 18. артефакты чатбота · 19. хеджирование ·
20. общие позитивные заключения · 21. эмодзи и формат-шум · 22. стоп-слова и усилители ·
23. мат-знаки в прозе · 24. техножаргон · 25. псевдоглубина · 26. анонсы вместо дела ·
27. рубленый драматизм · 28. формулы афоризмов · 29. фальшивая доверительность ·
30. заголовок и его пересказ · 31. резюмирующие заключения · 32. спекулятивное заполнение ·
33. повтор глагола в соседних предложениях · 34. стопка абзацев без связок ·
35. деепричастие с потерей субъекта · 36. калькированная сочетаемость ·
37. псевдо-терапевтический регистр · 38. машинный скелет текста

A single marker proves nothing. Three markers of one pattern in one paragraph is
a finding; one «однако» is a sentence. Weight the cluster, not the word.

## Не заменять слоп родственным слопом

Замена — не правка. «ключевой» на «важнейший», «не только X, но и Y» на
«как X, так и Y», длинное тире на двоеточие — это тот же приём в другой
одежде. Лечится удалением или конкретикой, и в `hint` пиши именно это.

## Что выживает

Факты, числа, имена, ссылки и призыв к действию остаются как есть. Правится
вода вокруг них. Если предложение несёт факт и при этом содержит маркер,
маркер — не повод трогать факт: цитируй только ту часть, которую надо
переписать, а не всё предложение.
