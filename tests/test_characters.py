"""Characters the candidate never types: in the instructions of everything that writes in their name, and named by
the voice check when one slips through."""
from career_agent import cvdata, db, voice, writer


def test_the_writers_and_the_voice_read_are_told_the_list(fake):
    for rules in (writer.writer_system("da"), voice.READ_SYSTEM.format(guide="Plain.", characters=voice.character_rules("da"))):
        assert "é, è" in rules and "(— and –)" in rules and "non-breaking spaces" in rules
        assert "æ, ø, å are ordinary letters" in rules and "{characters}" not in rules
    assert "ordinary letters" not in voice.character_rules("en")
    assert "ä, ö, ü, ß are ordinary letters" in voice.character_rules("de")


def test_accents_dashes_quotes_symbols_and_invisible_characters_are_found():
    found = voice.banned_characters("Det sker i én transaktion – eller… “slet ikke” → 3 × om dagen. Dér. Dér og dér.", "da")
    assert found == ["“én”", "“Dér”", "“dér”", "– (en dash)", "… (one-character ellipsis)", "“ (curly or angled quote)",
                     "” (curly or angled quote)", "→", "×", "an invisible character, such as a non-breaking space"]
    assert voice.banned_characters("Én idé. Idéen er god 🎉") == ["“Én”", "“idé”", "“Idéen”", "🎉"]


def test_the_keyboard_danish_letters_and_names_are_fine():
    plain = ("Hej José,\n\nJeg kender C#, X++ og F&U, 30 % af \"tiden\", API'er på Søndre Allé og hos Nestlé. "
             "Min Pokédex-app: æøå ÆØÅ!")
    assert voice.banned_characters(plain, "da") == []
    assert voice.banned_characters("schöne Grüße", "de") == [] and voice.banned_characters("schöne", "da") == ["“schöne”"]


def test_the_voice_check_names_them_in_the_letter_the_subject_and_the_cv(fake):
    letter = "Hej Mads\n\n" + "Det hele bliver skrevet i én transaktion, og så virker det bare hver gang. " * 3
    clean = letter.replace("én", "en")
    assert voice.check(clean, "da")["score"] - voice.check(letter, "da")["score"] == 8
    data = cvdata.clean({"language": "da", "label": "Udvikler", "education": [
        {"institution": "HTX", "degree": "Student", "start": "2019", "end": "2022", "highlights": ["Pris for bedste idé"]}]})
    app = {"letter": letter, "subject": "Ansøgning – udvikler", "language": "da", "cv": cvdata.to_markdown(data),
           "cv_data": db.jdump(data)}
    notes = voice.check_application(app)["notes"]
    assert "Characters you never write: “én”." in notes
    assert "Subject: characters you never write: – (en dash)." in notes
    assert "CV: characters you never write: “idé”." in notes, "the dashes in its periods are layout"
    assert "CV: characters you never write: “idé”." in voice.check_application({**app, "cv_data": None})["notes"]
    data["education"][0]["highlights"] = ["Pris for bedste ide"]
    ok = {"letter": clean, "subject": "Ansøgning: udvikler", "language": "da", "cv": cvdata.to_markdown(data)}
    for cv_data in (db.jdump(data), None):
        assert not any("never write" in n for n in voice.check_application({**ok, "cv_data": cv_data})["notes"])
