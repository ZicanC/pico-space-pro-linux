/* psl_json.h - a small JSON reader for the simulator's own files (room, manifest).
 * Parses a whole document into a tree. Numbers are doubles, strings are UTF-8 with the
 * usual escapes (\uXXXX is decoded for the basic plane only). Not a general-purpose parser:
 * documents are limited to PSL_JSON_MAX_DEPTH levels. */
#ifndef PSL_JSON_H
#define PSL_JSON_H

#include <stddef.h>

enum psl_json_type { PSL_JSON_NULL, PSL_JSON_BOOL, PSL_JSON_NUMBER, PSL_JSON_STRING, PSL_JSON_ARRAY, PSL_JSON_OBJECT };

struct psl_json {
    enum psl_json_type type;
    double number;              /* NUMBER, BOOL (0 / 1) */
    char *string;               /* STRING; member name when inside an object */
    char *key;
    struct psl_json *child;     /* first element / member */
    struct psl_json *next;      /* next sibling */
    size_t count;               /* number of children */
};

/* NULL on a syntax error (*error_offset says where) or when out of memory. */
struct psl_json *psl_json_parse(const char *text, size_t len, size_t *error_offset);
struct psl_json *psl_json_load(const char *path);
void psl_json_free(struct psl_json *v);

const struct psl_json *psl_json_get(const struct psl_json *obj, const char *key);
const struct psl_json *psl_json_at(const struct psl_json *arr, size_t i);
/* Fill out[n] from an array of exactly n numbers. 0 on success. */
int psl_json_numbers(const struct psl_json *arr, double *out, size_t n);

#ifdef PSL_JSON_IMPLEMENTATION
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define PSL_JSON_MAX_DEPTH 32

struct psl_json_ctx { const char *p, *end, *start; };

static void psl_json_ws(struct psl_json_ctx *c)
{
    while (c->p < c->end && (*c->p == ' ' || *c->p == '\n' || *c->p == '\t' || *c->p == '\r'))
        c->p++;
}

static char *psl_json_str(struct psl_json_ctx *c)
{
    if (c->p >= c->end || *c->p != '"')
        return NULL;
    c->p++;
    char *out = malloc((size_t)(c->end - c->p) + 1), *o = out;
    if (!out)
        return NULL;
    while (c->p < c->end && *c->p != '"') {
        unsigned char ch = (unsigned char)*c->p++;
        if (ch < 0x20)
            goto bad;
        if (ch != '\\') {
            *o++ = (char)ch;
            continue;
        }
        if (c->p >= c->end)
            goto bad;
        switch (*c->p++) {
        case '"': *o++ = '"'; break;
        case '\\': *o++ = '\\'; break;
        case '/': *o++ = '/'; break;
        case 'b': *o++ = '\b'; break;
        case 'f': *o++ = '\f'; break;
        case 'n': *o++ = '\n'; break;
        case 'r': *o++ = '\r'; break;
        case 't': *o++ = '\t'; break;
        case 'u': {
            unsigned cp = 0;
            if (c->end - c->p < 4)
                goto bad;
            for (int i = 0; i < 4; i++) {
                char h = *c->p++;
                cp <<= 4;
                if (h >= '0' && h <= '9') cp |= (unsigned)(h - '0');
                else if (h >= 'a' && h <= 'f') cp |= (unsigned)(h - 'a' + 10);
                else if (h >= 'A' && h <= 'F') cp |= (unsigned)(h - 'A' + 10);
                else goto bad;
            }
            if (cp < 0x80) {
                *o++ = (char)cp;
            } else if (cp < 0x800) {
                *o++ = (char)(0xc0 | (cp >> 6));
                *o++ = (char)(0x80 | (cp & 0x3f));
            } else {
                *o++ = (char)(0xe0 | (cp >> 12));
                *o++ = (char)(0x80 | ((cp >> 6) & 0x3f));
                *o++ = (char)(0x80 | (cp & 0x3f));
            }
            break;
        }
        default: goto bad;
        }
    }
    if (c->p >= c->end)
        goto bad;
    c->p++;
    *o = 0;
    return out;
bad:
    free(out);
    return NULL;
}

static struct psl_json *psl_json_value(struct psl_json_ctx *c, int depth)
{
    if (depth > PSL_JSON_MAX_DEPTH)
        return NULL;
    psl_json_ws(c);
    if (c->p >= c->end)
        return NULL;
    struct psl_json *v = calloc(1, sizeof *v);
    if (!v)
        return NULL;
    const char ch = *c->p;
    if (ch == '{' || ch == '[') {
        const char close = ch == '{' ? '}' : ']';
        struct psl_json **tail = &v->child;
        v->type = ch == '{' ? PSL_JSON_OBJECT : PSL_JSON_ARRAY;
        c->p++;
        psl_json_ws(c);
        if (c->p < c->end && *c->p == close) {
            c->p++;
            return v;
        }
        for (;;) {
            char *key = NULL;
            if (v->type == PSL_JSON_OBJECT) {
                psl_json_ws(c);
                key = psl_json_str(c);
                psl_json_ws(c);
                if (!key || c->p >= c->end || *c->p != ':') {
                    free(key);
                    goto bad;
                }
                c->p++;
            }
            struct psl_json *item = psl_json_value(c, depth + 1);
            if (!item) {
                free(key);
                goto bad;
            }
            item->key = key;
            *tail = item;
            tail = &item->next;
            v->count++;
            psl_json_ws(c);
            if (c->p < c->end && *c->p == ',') {
                c->p++;
                continue;
            }
            if (c->p < c->end && *c->p == close) {
                c->p++;
                return v;
            }
            goto bad;
        }
    }
    if (ch == '"') {
        v->type = PSL_JSON_STRING;
        v->string = psl_json_str(c);
        if (!v->string)
            goto bad;
        return v;
    }
    if (c->end - c->p >= 4 && !memcmp(c->p, "true", 4)) {
        v->type = PSL_JSON_BOOL;
        v->number = 1;
        c->p += 4;
        return v;
    }
    if (c->end - c->p >= 5 && !memcmp(c->p, "false", 5)) {
        v->type = PSL_JSON_BOOL;
        c->p += 5;
        return v;
    }
    if (c->end - c->p >= 4 && !memcmp(c->p, "null", 4)) {
        c->p += 4;
        return v;
    }
    if (ch == '-' || (ch >= '0' && ch <= '9')) {
        char buf[64];
        size_t n = 0;
        while (c->p + n < c->end && n < sizeof buf - 1 && strchr("+-0123456789.eE", c->p[n]))
            n++;
        memcpy(buf, c->p, n);
        buf[n] = 0;
        char *endp;
        v->type = PSL_JSON_NUMBER;
        v->number = strtod(buf, &endp);
        if (endp == buf || *endp)
            goto bad;
        c->p += n;
        return v;
    }
bad:
    psl_json_free(v);
    return NULL;
}

struct psl_json *psl_json_parse(const char *text, size_t len, size_t *error_offset)
{
    struct psl_json_ctx c = { text, text + len, text };
    struct psl_json *v = psl_json_value(&c, 0);
    if (v) {
        psl_json_ws(&c);
        if (c.p != c.end) {
            psl_json_free(v);
            v = NULL;
        }
    }
    if (!v && error_offset)
        *error_offset = (size_t)(c.p - c.start);
    return v;
}

struct psl_json *psl_json_load(const char *path)
{
    FILE *f = fopen(path, "rb");
    if (!f)
        return NULL;
    char *buf = NULL;
    size_t len = 0, cap = 0;
    for (;;) {
        if (len == cap) {
            cap = cap ? cap * 2 : 65536;
            char *nb = realloc(buf, cap);
            if (!nb) {
                free(buf);
                fclose(f);
                return NULL;
            }
            buf = nb;
        }
        size_t r = fread(buf + len, 1, cap - len, f);
        if (r == 0)
            break;
        len += r;
    }
    fclose(f);
    struct psl_json *v = psl_json_parse(buf, len, NULL);
    free(buf);
    return v;
}

void psl_json_free(struct psl_json *v)
{
    while (v) {
        struct psl_json *next = v->next;
        psl_json_free(v->child);
        free(v->string);
        free(v->key);
        free(v);
        v = next;
    }
}

const struct psl_json *psl_json_get(const struct psl_json *obj, const char *key)
{
    if (!obj || obj->type != PSL_JSON_OBJECT)
        return NULL;
    for (const struct psl_json *m = obj->child; m; m = m->next)
        if (m->key && !strcmp(m->key, key))
            return m;
    return NULL;
}

const struct psl_json *psl_json_at(const struct psl_json *arr, size_t i)
{
    if (!arr || arr->type != PSL_JSON_ARRAY)
        return NULL;
    const struct psl_json *m = arr->child;
    while (m && i--)
        m = m->next;
    return m;
}

int psl_json_numbers(const struct psl_json *arr, double *out, size_t n)
{
    if (!arr || arr->type != PSL_JSON_ARRAY || arr->count != n)
        return -1;
    size_t i = 0;
    for (const struct psl_json *m = arr->child; m; m = m->next) {
        if (m->type != PSL_JSON_NUMBER)
            return -1;
        out[i++] = m->number;
    }
    return 0;
}
#endif /* PSL_JSON_IMPLEMENTATION */
#endif /* PSL_JSON_H */
