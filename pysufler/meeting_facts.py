"""Conservative checks for Russian meeting evidence. No model or profile state."""
import re

JIRA = re.compile(r"(?<![\w-])[A-Z][A-Z0-9_]{1,14}-[1-9]\d*(?![\w-])")

_DAY = (r"(?:понедельник[ау]?|вторник[ау]?|сред[ауеы]|четверг[ау]?|пятниц[ауеы]|"
        r"суббот[ауеы]|воскресень[яюе]|сегодня|завтра|послезавтра)")
_MONTH = r"(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)"
_DATE = (rf"(?:\d{{1,2}}(?:-го)?\s+{_MONTH}(?:\s+20\d\d(?:\s+года)?)?|"
         r"\d{4}-\d\d-\d\d|(?:0?[1-9]|[12]\d|3[01])[./](?:0?[1-9]|1[0-2])"
         r"(?:[./](?:\d{4}|\d\d))?(?![./]\d))")
_TIME = r"(?:[01]?\d|2[0-3]):[0-5]\d"
_WHEN = rf"(?:{_TIME}(?:\s+{_DATE})?|(?:{_DATE}|{_DAY})(?:,?\s+(?:в |до )?{_TIME})?)"
_DEADLINE = re.compile(
    rf"\b(?:срок(?: выполнения)?\s*[:—–-]?\s*|(?=(?:до|к|не позднее)\s|(?:после)?завтра\b|сегодня\b))"
    rf"((?:(?:до|к|не позднее)\s+)?{_WHEN}|(?:до конца|к концу) (?:рабочего )?"
    rf"(?:дня|недели|месяца|квартала|года|{_MONTH}))(?!\w)", re.I)
_CALENDAR = re.compile(rf"(?<![\w.]){_WHEN}(?!\w)", re.I)
_TECH = re.compile(r"\b(?:[a-zA-Z]*\d+\.\d+(?:\.\d+)*(?:[-+]\w+)?|[A-Z]{2,}\d*|"
                   r"[A-Z][a-z]+[A-Z]\w+|(?i:версия|контур|стенд|сборка|окружение))\b")
_FUTURE = (r"(?:подготовит|пришл[её]т|проверит|обновит|отправит|предоставит|передаст|"
           r"согласует|уточнит|провед[её]т|создаст|собер[её]т|выложит|добавит|исправит|"
           r"сделает|настроит|подтвердит|возьм[её]т|реализует|обеспечит|завершит|откроет|"
           r"перенес[её]т|оформит|покажет|долж(?:ен|на|ны)|обязуется)")
_NAME = r"[А-ЯЁ][а-яё]{1,30}(?:-[А-ЯЁ][а-яё]{1,24})?"
_ACTOR = rf"(?:[А-ЯЁ]\.\s*[А-ЯЁ]\.\s*{_NAME}|{_NAME}(?:\s+{_NAME})?)"
_SUBJECT = re.compile(rf"^({_ACTOR})\s+{_FUTURE}\b")
_OWNER = re.compile(rf"\b(?i:ответственн(?:ый|ая)|исполнитель)\s*(?:[:—–-]\s*)?({_ACTOR})(?=\s*[,.;!?]|$)")
_NOT_PERSON = {
    "кто", "он", "она", "они", "мы", "это", "тот", "его", "потом", "далее", "затем",
    "команда", "отдел", "система", "сервис", "бот", "модель", "скрипт", "программа",
    "сегодня", "завтра", "вчера", "теперь", "позже", "заказчик", "проект", "релиз",
    "руководитель", "группа", "приложение", "сервер", "спикер", "срок", "задача",
    "надо", "нужно", "отчёт", "отчет", "план", "подрядчик", "автоматизация", "файл",
    "сначала", "после", "исполнитель", "документ", "поддержка", "робот", "интеграция",
    "заявка", "документация", "проверка", "сборка", "версия", "встреча",
    "регистрация", "данные", "обновление", "запрос", "работа", "решение", "тест",
}
_ACTION = re.compile(
    rf"\b{_FUTURE}\b|\b(?:нужно|необходимо|требуется|надо|поручили|поручено|поручаю|"
    r"ответственн(?:ый|ая)|исполнитель|беру на себя|обязуюсь|должны|прошу)\b|"
    r"^(?:уточнить|обновить|собрать|передать|подготовить|согласовать|сделать|проверить|"
    r"настроить|отправить|исправить|создать|добавить|подготовлю|проверю|пришлю|уточню)\b", re.I)
_DECISION = re.compile(r"\b(?:решили|решено|договорились|согласовали|согласовано|утвердили|"
                       r"утвержден[оыа]?|приняли|принято|выбрали|одобрили|подтвердили|"
                       r"остановились на|зафиксировали)\b")
_DOUBT = re.compile(
    r"\b(?:не (?:реш\w*|договор\w*|прин\w*|согласова\w*|утверд\w*|утвержд\w*|назнач\w*|"
    r"поруч\w*|определ\w*|подтвер\w*|нужно|требуется|надо|будет)|предлага\w*|может быть|"
    r"возможно|пока не|если|давайте обсудим|подумаем|предложени\w*|отменили|"
    r"приняли к сведению|планирует\w*|предварительн\w*|решени\w* нет|"
    r"обсудим|может ли|мог бы|могла бы|хотелось бы|нет решения|"
    r"необязательно|предложил[аи]?|отказались|сомнева\w*)\b")
_OPEN = re.compile(r"\b(?:неясно|неизвестно|открыт\w* вопрос|вопрос [^.!?]{0,80}(?:пока |ещ[её] )?открыт|осталось выяснить|"
                   r"пока не (?:реш\w*|определ\w*|утвержд\w*|согласова\w*)|требует уточнения)\b")
_RESOLVED_QUERY = re.compile(r"\b(?:выяснили|уточнили|уже знаем|известно|понятно),?\s+"
                             r"(?:кто|когда|сколько|где|какой|какая|какие|какое)\b")
_SCHEDULED = re.compile(r"\b(?:состоится|откроется|откроем|закроется|закроем|начн[её]тся|начн[её]м|завершится|стартует|"
                        r"назначен[аоы]?|запланирован[аоы]?)\b")


def category(source):
    """Validate a proposed classification without inferring an agreement."""
    text = source.casefold().replace("ё", "е")
    if "?" in source or re.match(r"^(?:кто|когда|сколько|почему|где|зачем|какой|какая|какие|какое|какую|какого)\b", text):
        return "questions"
    if _RESOLVED_QUERY.search(text):
        return None
    # Missing metadata does not negate an otherwise explicit assignment.
    main = re.split(r"[,;]\s*(?:но )?(?:ответственн\w*|исполнитель|срок\w*|дат\w*)"
                    r"\s+(?:пока )?не\b", text)[0]
    if _OPEN.search(main) and not re.search(r"\b(?:уже )?(?:закрыт|решен|снят)\b", main):
        return "questions"
    if _DOUBT.search(main) or re.match(r"^(?:срок|ответственный|исполнитель|дата)\s+(?:пока )?не\b", main):
        return "questions" if _OPEN.search(main) else None
    if _DECISION.search(main):
        return "decisions"
    if _ACTION.search(main) and not re.search(
            r"\b(?:уже (?:готов\w*|сдела\w*)|проверили|выполнили|пришло|дошла|завершили|сделали|"
            r"выполнен\w*|завершен\w*|не \w+ит)\b", main):
        return "actions"
    return None


def task_fields(row):
    """Only take assignments and deadlines tied to the action in this sentence."""
    text = row["text"]
    row["owner"] = row["due"] = ""
    if not re.search(r"\b(?:без срока|срок\w* (?:пока )?не|дат\w* (?:пока )?не)\b", text, re.I):
        dates = list(dict.fromkeys(m[1] for m in _DEADLINE.finditer(text)))
        if len(dates) == 1:
            row["due"] = dates[0]
    if re.search(r"\b(?:ответственн\w*|исполнитель)\s+(?:пока )?не\b", text, re.I):
        return
    matches = {m[1] for m in (_SUBJECT.match(text), *_OWNER.finditer(text)) if m}
    if len(matches) == 1:
        name, = matches
        if name.split()[0].casefold() not in _NOT_PERSON:
            row["owner"] = name


def dated(text):
    return bool(_CALENDAR.search(text))


def dated_event(text):
    """Keep stated calendar milestones distinct from decisions and assignments."""
    normalized = text.casefold().replace("ё", "е")
    return (dated(text) and bool(_SCHEDULED.search(normalized))
            and not (_DOUBT.search(normalized) or "?" in text
                     or re.search(r"\b(?:не|вряд ли|ориентировочно|ожида[ею]тся)\b", normalized)))


def has_reference(text):
    """Keep verbatim dates and technical identifiers even when an extractor skips them."""
    return dated(text) or bool(_TECH.search(text))


def sentences(text):
    # Keep initials, versions and dates intact. Separate clauses with different
    # subjects so that a decision cannot absorb an assignment or its deadline.
    parts = re.split(r"(?<!\b[А-ЯЁ]\.)(?<!\bг\.)(?<=[.!?])\s+|"
                     r"\s+(?=Решили\b|Договорились\b|Согласовали\b|Сколько\b|Когда\b|Как\b|Кто\b)", text)
    for part in parts:
        # "Если успеем, Анна подготовит…" is not a commitment.
        if "?" in part or _DOUBT.search(part.casefold().replace("ё", "е")):
            yield part
        else:
            yield from re.split(
                rf"(?:[,;]\s+(?:[аи]\s+)?|\s+и\s+)(?={_ACTOR}\s+{_FUTURE}\b|"
                r"(?:[Нн]ужно|[Нн]еобходимо|[Тт]ребуется)\b)", part)
