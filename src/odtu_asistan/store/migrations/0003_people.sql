-- 0003: tam katılımcı listesi ve kişi profilleri (M1 Adım 4).
-- Kemal'in kararı (2026-11-10): Moodle'ın öğrenciye gösterdiği katılımcı bilgisi
-- lokal depoda tutulur. Metin alanları güvenilmez dış içeriktir.

CREATE TABLE people (
    id                  INTEGER PRIMARY KEY,
    source              TEXT NOT NULL,
    external_id         TEXT NOT NULL,     -- Moodle userid
    fullname            TEXT NOT NULL,
    firstname           TEXT,
    lastname            TEXT,
    email               TEXT,
    city                TEXT,
    country             TEXT,
    department          TEXT,
    idnumber            TEXT,
    description         TEXT,              -- güvenilmez (profil açıklaması, düz metin)
    customfields        TEXT,              -- JSON [{shortname, name, value}], güvenilmez
    firstaccess         TEXT,
    lastaccess          TEXT,
    fetched_at          TEXT NOT NULL,     -- roster'dan en son görüldüğü an
    -- Yalnızca tek kişi tazelemesinde (refresh_person) dolanlar:
    timezone            TEXT,
    suspended           INTEGER,
    online              INTEGER,
    profile_url         TEXT,
    profile_fetched_at  TEXT,
    UNIQUE (source, external_id)
);

-- Kişinin benimle ortak her dersindeki rolü ve grupları.
CREATE TABLE course_members (
    course_id         INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    person_id         INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    kind              TEXT NOT NULL,       -- kadro | öğrenci | tanınmayan
    roles             TEXT NOT NULL,       -- kısa adlar, virgülle
    role_names        TEXT NOT NULL,       -- görünen adlar, virgülle
    groups            TEXT NOT NULL,       -- JSON [ad], güvenilmez
    lastcourseaccess  TEXT,
    PRIMARY KEY (course_id, person_id)
);
CREATE INDEX course_members_person ON course_members(person_id);

-- enrolledcourses: kişinin görünen tüm dersleri (benimle ortak olmayanlar da).
CREATE TABLE person_courses (
    person_id    INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    external_id  TEXT NOT NULL,            -- Moodle course id
    shortname    TEXT NOT NULL,
    fullname     TEXT NOT NULL,
    PRIMARY KEY (person_id, external_id)
);
