/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef SVCU_NOTIFY_H
#define SVCU_NOTIFY_H
typedef struct Notifier Notifier;
struct Notifier {
    void (*notify)(Notifier *notifier, void *data);
    Notifier *next;
};
typedef struct NotifierList {
    Notifier *head;
} NotifierList;
static inline void notifier_list_init(NotifierList *l) { l->head = 0; }
static inline void notifier_list_add(NotifierList *l, Notifier *n)
{
    Notifier **p = &l->head;
    while (*p) {
        p = &(*p)->next;
    }
    n->next = 0;
    *p = n;
}
static inline void notifier_list_notify(NotifierList *l, void *data)
{
    Notifier *n, *next;
    for (n = l->head; n; n = next) {
        next = n->next;
        n->notify(n, data);
    }
}
#endif
