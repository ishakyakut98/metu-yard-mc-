"""Sahte bir Moodle dünyası: alan adları Bilkent Moodle 5.1.7 `doctor --shapes`
çıktısından (2026-11-10), duyuru ve quiz alanları Moodle 5.1 kaynağından.
Bütün değerler uydurmadır; gerçek kişisel veri yok.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

T0 = 1_767_225_600  # 2026-01-01T00:00:00Z
DAY = 86_400
BASE = "https://moodle.example.test/current"


def course(cid: int, short: str, full: str) -> dict[str, Any]:
    return {"id": cid, "shortname": short, "fullname": full, "displayname": full, "visible": 1,
            "startdate": T0, "enddate": T0 + 120 * DAY, "lastaccess": T0, "format": "topics",
            "summary": "", "summaryformat": 1, "category": 1, "completed": False, "hidden": False}


def file_entry(name: str, path: str = "/", created: int | None = T0) -> dict[str, Any]:
    return {"type": "file", "filename": name, "filepath": path, "filesize": 1000,
            "fileurl": f"{BASE}/webservice/pluginfile.php/1/x{path}{name}", "timecreated": created,
            "timemodified": created or T0, "sortorder": 0, "userid": 1, "author": "X", "license": None,
            "mimetype": "application/pdf", "isexternalfile": False}


def module(cmid: int, modname: str, name: str, contents: list | None = None,
           description: str | None = None, uservisible: bool = True) -> dict[str, Any]:
    m: dict[str, Any] = {"id": cmid, "instance": cmid * 10, "modname": modname, "name": name,
                         "url": f"{BASE}/mod/{modname}/view.php?id={cmid}", "uservisible": uservisible,
                         "visible": 1, "visibleoncoursepage": 1, "dates": [], "customdata": "{}",
                         "contextid": cmid + 1000, "completion": 0, "noviewlink": False}
    if contents is not None:
        m["contents"] = contents
    if description is not None:
        m["description"] = description
    return m


def assignment(aid: int, course_id: int, name: str, due: int, intro: str = "") -> dict[str, Any]:
    return {"id": aid, "cmid": aid + 5000, "course": course_id, "name": name, "intro": intro,
            "introformat": 1, "duedate": due, "allowsubmissionsfromdate": due - 7 * DAY,
            "cutoffdate": 0, "timemodified": T0, "gradingduedate": 0, "configs": []}


def discussion(did: int, subject: str, message: str, created: int) -> dict[str, Any]:
    # 'id' gönderi kimliği, 'discussion' tartışma kimliği (Moodle 5.1 kaynağı).
    return {"id": did + 70000, "discussion": did, "name": subject, "subject": subject,
            "message": message, "messageformat": 1, "created": created, "modified": created,
            "timemodified": created, "userid": 9, "parent": 0, "pinned": False, "numreplies": 0,
            "numunread": 1, "userfullname": "Instructor X"}


def quiz(qid: int, course_id: int, name: str, timeopen: int, timeclose: int) -> dict[str, Any]:
    return {"id": qid, "coursemodule": qid + 9000, "course": course_id, "name": name, "intro": "",
            "introformat": 1, "timeopen": timeopen, "timeclose": timeclose}


def grade_item(gid: int, name: str | None, *, itemtype: str = "mod", module: str | None = "assign",
               raw: float | None = None, formatted: str | None = None, graded: int | None = None,
               feedback: str = "", weight: str | None = None, cmid: int | None = None) -> dict[str, Any]:
    g: dict[str, Any] = {
        "id": gid, "itemname": name, "itemtype": itemtype, "itemmodule": module, "iteminstance": gid * 3,
        "itemnumber": 0, "idnumber": None, "categoryid": 1, "outcomeid": None, "scaleid": None,
        "locked": None, "graderaw": raw,
        "gradeformatted": formatted if formatted is not None else ("-" if raw is None else f"{raw:.2f}"),
        "grademin": 0, "grademax": 100, "rangeformatted": "0–100",
        "percentageformatted": "-" if raw is None else f"{raw:.2f} %",
        "gradedategraded": graded, "gradedatesubmitted": None, "gradehiddenbydate": False,
        "gradeishidden": False, "gradeislocked": None, "gradeisoverridden": None,
        "gradeneedsupdate": False, "feedback": feedback, "feedbackformat": 1,
    }
    if weight is not None:
        g["weightformatted"] = weight
        g["weightraw"] = 0
    if cmid is not None:
        g["cmid"] = cmid
    return g


def person(uid: int, fullname: str, *roles: str, **extra: Any) -> dict[str, Any]:
    names = {"editingteacher": "Teacher", "teacher": "Non-editing teacher", "ta_editing": "TA (editing)",
             "student": "Student"}
    return {"id": uid, "fullname": fullname,
            "roles": [{"roleid": i + 1, "name": names.get(r, r), "shortname": r, "sortorder": i}
                      for i, r in enumerate(roles)], **extra}


@dataclass
class World:
    courses: list[dict[str, Any]] = field(default_factory=list)
    contents: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    assignments: list[dict[str, Any]] = field(default_factory=list)
    statuses: dict[int, str] = field(default_factory=dict)
    # ödev id → teslimin Moodle'daki zamanı (submission.timemodified, epoch)
    submission_times: dict[int, int] = field(default_factory=dict)
    forums: list[dict[str, Any]] = field(default_factory=list)
    discussions: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    quizzes: list[dict[str, Any]] = field(default_factory=list)
    grades: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    people: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    groups: list[dict[str, Any]] = field(default_factory=list)
    # Tek kişi profili (core_user_get_course_user_profiles): userid → ek/üzerine yazan alanlar
    profiles: dict[int, dict[str, Any]] = field(default_factory=dict)
    online: dict[int, bool] = field(default_factory=dict)
    userid: int = 4242
    # ders id → ilk bölümün özeti (HTML); hocalar planı/duyuruyu çoğu zaman buraya yazar
    section_summary: dict[int, str] = field(default_factory=dict)
    # wsfunction (+ isteğe bağlı parametre değeri) → errorcode: o çağrı hata verir
    failing: dict[str, str] = field(default_factory=dict)

    def _error(self, key: str) -> dict[str, Any] | None:
        if key in self.failing:
            return {"exception": "moodle_exception", "errorcode": self.failing[key], "message": "fail"}
        return None

    def routes(self) -> dict[str, Any]:
        def site_info(form):
            return {"sitename": "Fake", "userid": self.userid, "functions": [], "release": "5.1.7",
                    "version": "1", "fullname": "Deniz Örnek", "userprivateaccesskey": "PK-SECRET"}

        def enrol(form):
            return self._error("core_enrol_get_users_courses") or copy.deepcopy(self.courses)

        def contents(form):
            cid = int(form["courseid"])
            return (self._error("core_course_get_contents")
                    or self._error(f"core_course_get_contents:{cid}")
                    or [{"id": cid * 100, "name": "Genel", "section": 0,
                         "summary": self.section_summary.get(cid, ""),
                         "summaryformat": 1, "visible": 1, "uservisible": True,
                         "modules": copy.deepcopy(self.contents.get(cid, []))}])

        def assigns(form):
            if err := self._error("mod_assign_get_assignments"):
                return err
            ids = [int(v) for k, v in form.items() if k.startswith("courseids[")]
            return {"courses": [{"id": c, "fullname": "", "shortname": "", "timemodified": T0,
                                 "assignments": [copy.deepcopy(a) for a in self.assignments if a["course"] == c]}
                                for c in ids], "warnings": []}

        def status(form):
            aid = int(form["assignid"])
            return {"lastattempt": {"submission": {"id": 1, "assignment": aid,
                                                   "status": self.statuses.get(aid, "new"),
                                                   "timemodified": self.submission_times.get(aid, 0)},
                                    "graded": False, "gradingstatus": "notgraded"}, "warnings": []}

        def forums(form):
            return self._error("mod_forum_get_forums_by_courses") or copy.deepcopy(self.forums)

        def discussions(form):
            fid = int(form["forumid"])
            return (self._error("mod_forum_get_forum_discussions")
                    or self._error(f"mod_forum_get_forum_discussions:{fid}")
                    or {"discussions": copy.deepcopy(self.discussions.get(fid, [])), "warnings": []})

        def quizzes(form):
            return self._error("mod_quiz_get_quizzes_by_courses") or {
                "quizzes": copy.deepcopy(self.quizzes), "warnings": []}

        def grades(form):
            cid = int(form["courseid"])
            return (self._error("gradereport_user_get_grade_items")
                    or self._error(f"gradereport_user_get_grade_items:{cid}")
                    or {"usergrades": [{"courseid": cid, "courseidnumber": "", "userid": self.userid,
                                        "userfullname": "Deniz Örnek", "useridnumber": "", "maxdepth": 2,
                                        "gradeitems": copy.deepcopy(self.grades.get(cid, []))}],
                        "warnings": []})

        def enrolled(form):
            cid = int(form["courseid"])
            return (self._error("core_enrol_get_enrolled_users")
                    or self._error(f"core_enrol_get_enrolled_users:{cid}")
                    or copy.deepcopy(self.people.get(cid, [])))

        def groups(form):
            return self._error("core_group_get_course_user_groups") or {
                "groups": copy.deepcopy(self.groups), "warnings": []}

        def profiles(form):
            if err := self._error("core_user_get_course_user_profiles"):
                return err
            uid, cid = int(form["userlist[0][userid]"]), int(form["userlist[0][courseid]"])
            base = next((copy.deepcopy(u) for u in self.people.get(cid, []) if u["id"] == uid), None)
            if base is None:
                return []
            return [base | copy.deepcopy(self.profiles.get(uid, {}))]

        def member_info(form):
            if err := self._error("core_message_get_member_info"):
                return err
            uid = int(form["userids[0]"])
            return [{"id": uid, "fullname": "x", "isonline": self.online.get(uid, False),
                     "showonlinestatus": True, "profileurl": f"https://moodle.test/user/profile.php?id={uid}"}]

        return {
            "gradereport_user_get_grade_items": grades,
            "core_enrol_get_enrolled_users": enrolled,
            "core_group_get_course_user_groups": groups,
            "core_user_get_course_user_profiles": profiles,
            "core_message_get_member_info": member_info,
            "core_webservice_get_site_info": site_info,
            "core_enrol_get_users_courses": enrol,
            "core_course_get_contents": contents,
            "mod_assign_get_assignments": assigns,
            "mod_assign_get_submission_status": status,
            "mod_forum_get_forums_by_courses": forums,
            "mod_forum_get_forum_discussions": discussions,
            "mod_quiz_get_quizzes_by_courses": quizzes,
        }


def standard_world() -> World:
    w = World()
    w.courses = [course(101, "CTIS 365", "CTIS 365 (All Sections)"),
                 course(102, "HCIV 101", "HCIV 101 (T. Örnek)")]
    w.contents = {
        101: [
            module(1, "forum", "Announcements"),
            module(2, "resource", "Week 1 Slides", [file_entry("w1.pdf")]),
            module(3, "folder", "Lab Files", [file_entry("lab1.pdf"), file_entry("data.csv", "/lab1/")]),
            module(4, "url", "Course page", [{"type": "url", "filename": "Course page",
                                              "filepath": None, "fileurl": "https://x.test",
                                              "timecreated": None, "timemodified": T0}]),
            module(5, "assign", "HW1"),
            module(6, "label", "Hidden note", description="<p>gizli</p>", uservisible=False),
            module(8, "subsection", "Labs"),
        ],
        102: [module(20, "page", "Syllabus", [], description="<p>Ders <b>planı</b></p>")],
    }
    w.assignments = [assignment(55, 101, "HW1", T0 + 3 * DAY, "<p>Do <b>this</b></p>"),
                     assignment(56, 101, "HW0", T0 - 30 * DAY),
                     assignment(57, 102, "Essay", T0 - 5 * DAY)]
    w.statuses = {55: "draft", 57: "submitted"}
    w.forums = [{"id": 901, "cmid": 1, "course": 101, "type": "news", "name": "Announcements",
                 "numdiscussions": 1},
                {"id": 902, "cmid": 7, "course": 101, "type": "general", "name": "Q&A"},
                {"id": 903, "cmid": 21, "course": 102, "type": "news", "name": "Announcements"}]
    w.discussions = {901: [discussion(3001, "Midterm room", "<p>Room B-201</p>", T0 - DAY)], 903: []}
    w.quizzes = [quiz(77, 102, "Quiz 1", T0 + DAY, T0 + 2 * DAY)]
    w.grades = {
        101: [grade_item(801, "HW0", raw=85.0, graded=T0 - 20 * DAY, feedback="<p>İyi iş</p>",
                         weight="20,00 %", cmid=5056),
              grade_item(802, "HW1", cmid=5055),
              grade_item(809, None, itemtype="course", module=None, raw=85.0)],
        102: [grade_item(810, "Essay", raw=None, cmid=5057)],
    }
    w.people = {
        101: [person(1, "Prof. Ayşe Hoca", "editingteacher", email="ayse@bilkent.test", city="Ankara",
                     description="<p>Ofis: <b>B-204</b></p>", lastaccess=T0, lastcourseaccess=T0,
                     customfields=[{"type": "text", "value": "CTIS", "name": "Bölüm", "shortname": "dept"}]),
              person(2, "Ali Asistan", "ta_editing", email="ali@bilkent.test"),
              person(3, "Can Okutman", "teacher"),
              person(4, "SINIF ARKADASI BIR", "student", email="bir@ug.bilkent.test", lastaccess=0,
                     groups=[{"id": 1, "name": "Section 2", "description": "", "descriptionformat": 1}],
                     enrolledcourses=[{"id": 101, "shortname": "CTIS 365", "fullname": "CTIS 365 (All Sections)"},
                                      {"id": 999, "shortname": "MATH 101", "fullname": "MATH 101 Calculus"}]),
              person(5, "SINIF ARKADASI IKI", "student"), person(6, "GIZEMLI ROL", "auditor"),
              person(4242, "Deniz Örnek", "student")],
        102: [person(7, "Dr. Mehmet Hoca", "editingteacher"), person(8, "SINIF ARKADASI UC", "student")],
    }
    w.groups = [{"id": 1, "name": "Section 2", "description": "", "descriptionformat": 1,
                 "idnumber": "", "courseid": 101}]
    return w
