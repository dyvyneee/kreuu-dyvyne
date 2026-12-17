"""Decide what a message is asking KREUU to do.

Rule-based on purpose: it is instant, free, predictable and easy to test.
Anything that doesn't match a rule falls through to CHAT, where the model
handles it with full conversation context anyway.
"""
from __future__ import annotations

import re

from .types import Action

_RULES: list[tuple[Action, re.Pattern[str]]] = [
    (Action.CONNECT, re.compile(r"^\s*(connect|link|setup|code)\s*:?\s*[a-f0-9]{8,16}\s*$", re.I)),
    (Action.MODE, re.compile(
        r"\b(be quiet|shush|keep quiet|stay quiet|stop (talking|interrupting)|mention only"
        r"|only (reply|speak|talk|respond) when (i |we |someone )?(mention|call|tag)\w*"
        r"|jump in|chime in|speak up|speak freely|join in|talk without|you can talk|feel free to talk"
        r"|reply to everything|always reply|talk more|talk less)\b", re.I)),
    (Action.PANEL, re.compile(r"^\s*panel\b|\b(panel|all of you|every one of you|each personality)\b", re.I)),
    (Action.PERSONA, re.compile(
        r"\b(personalit(y|ies)|personas?|switch to|be the|be a|be my|become the|change (your )?(voice|vibe|personality))\b", re.I)),
    (Action.HELP, re.compile(r"^\s*(help|what can you do|commands)\b\??\s*$", re.I)),
    (Action.EXPORT, re.compile(
        r"^\s*export\b|\b(progress (report|doc|document|update|page)|status report|decision log|"
        r"export (our |the )?(decisions|progress|notes)|document (our|the) (decisions|progress))\b", re.I)),
    (Action.FORGET, re.compile(r"\bforget (about )?me\b|\b(delete|erase|remove) (all )?(of )?my (messages|data|stuff)\b|"
                               r"\bwhat (do|did) you (have|know|keep|store|remember) (on|about) me\b|"
                               r"\b(forget|delete|remove|undo)\b.*\b(decision|that|last|everything|memory)\b|"
                               r"^\s*(undo|restore( that| it)?)\s*[.!]*$", re.I)),
    (Action.LIST_DECISIONS, re.compile(
        r"\b(what|which|list|show|remind)\b.*\b(decide|decided|decisions?|agreed)\b"
        r"|\bdecisions?\s*(list|so far)\b|^\s*decisions\??\s*$", re.I)),
    (Action.REMIND, re.compile(
        r"\bremind (me|us|everyone|everybody|the group|the team|all|@?\w+)\b.*\b(to|that|about|on|at|by|in|"
        r"tomorrow|tonight|next|every)\b|\bset (a )?reminder\b", re.I)),
    (Action.BACKFILL, re.compile(
        r"\b(read|go through|learn|scan|load)\b.*\b(old|older|past|previous|earlier)\b.*\b(messages|chats?|history|conversation)\b"
        r"|\b(read|load) (the |our )?(chat |group |server )?history\b", re.I)),
    (Action.LOG_DECISION, re.compile(
        r"\b(log|save|record|note|remember|lock)\b.*\b(that|this|decision|it)\b"
        r"|^\s*decision\s*:|\bwe('ve| have)? (decided|agreed)\b", re.I)),
    (Action.EXTRACT_ACTIONS, re.compile(
        r"\b(action (items?|points?)|to-?dos?|who('s| is) doing what|tasks?|next steps for (us|everyone))\b", re.I)),
    (Action.SEARCH, re.compile(
        r"\bwhen did (we|i|you|he|she|they|\w+) (talk|discuss|mention|say|decide|agree|share|post|send)"
        r"|\b(find|search( for)?|look for|dig up) (the )?(message|messages|where|when|what|that|chat)\b"
        r"|\bdid (anyone|anybody|someone|\w+) (ever )?(mention|say|talk about|share|post)"
        r"|\bwho (said|mentioned|suggested|shared|posted)\b|\bwhat did (\w+) say about\b", re.I)),
    (Action.READ, re.compile(
        r"https?://|\b(read|open|check|summar(ise|ize)|look at|go through|analy[sz]e|review|what does|what's in)\b.*"
        r"\b(this|that|the|my|our|attached)?\s*(doc|document|pdf|file|link|article|page|attachment|slides?|deck|"
        r"spreadsheet|sheet|image|photo|picture|screenshot|website|site|url)\b", re.I)),
    (Action.CATCH_UP, re.compile(
        r"\b(catch me up|catch[- ]?up|what did i miss|what have i missed|fill me in|i('m| am) back|since i (left|was (away|gone|offline))"
        r"|what('s| has) been happening)\b", re.I)),
    (Action.RECAP, re.compile(
        r"\b(summar(ise|ize|y)|recap|tl;?dr|what happened|highlights?|digest)\b.*\b(today|yesterday|this week|last week|"
        r"past week|this month|last month|past month|(last|past) \d{1,3} (days?|weeks?|months?|hours?)|since \w+day)\b", re.I)),
    (Action.NEWS, re.compile(
        r"\b(news|headlines?|breaking|latest (on|about|from|in|news|updates?)|updates? on|what'?s (happening|going on)"
        r"( (in|with|around|across|now|today|right now))?|what is (happening|going on)|current events|trending|world (news|updates?))\b", re.I)),
    (Action.SUMMARISE, re.compile(
        r"\b(summar(ise|ize|y)|recap|tl;?dr|what happened)\b", re.I)),
    (Action.CHALLENGE, re.compile(
        r"\b(challenge|poke holes|devil'?s advocate|critique|what could go wrong|risks?|be honest|roast)\b", re.I)),
    (Action.BRAINSTORM, re.compile(r"\b(brainstorm|ideas? for|give (us|me) ideas|suggest (some|a few))\b", re.I)),
    (Action.RESEARCH, re.compile(
        r"\b(research|look (it|this) up|find out|compare|explain|how does|what is|who is|why does)\b", re.I)),
]


def classify(text: str) -> Action:
    cleaned = strip_mention(text)
    for action, pattern in _RULES:
        if pattern.search(cleaned):
            return action
    return Action.CHAT


_MENTION = re.compile(r"(<@!?\d+>|@kreuu\b)[,:]?\s*", re.I)


def strip_mention(text: str) -> str:
    return _MENTION.sub("", text).strip()


def mentions_kreuu(text: str, bot_name: str = "KREUU") -> bool:
    return re.search(rf"@{re.escape(bot_name)}\b", text, re.I) is not None
