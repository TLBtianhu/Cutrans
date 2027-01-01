// C ABI for the BSD-licensed Open JTalk frontend. One handle per worker.
#include <cstdlib>
#include <cstring>
#include <new>
#include "mecab.h"
#include "njd.h"
#include "jpcommon.h"
#include "text2mecab.h"
#include "mecab2njd.h"
#include "njd2jpcommon.h"
#include "njd_set_accent_phrase.h"
#include "njd_set_accent_type.h"
#include "njd_set_digit.h"
#include "njd_set_long_vowel.h"
#include "njd_set_pronunciation.h"
#include "njd_set_unvoiced_vowel.h"
static bool match(const char *a, const char *b) { return a && std::strcmp(a,b)==0; }
// Shift accent nuclei away from long/special morae, then adjust auxiliary
// verbs after the nucleus. Pronunciation strings are in UTF-8 katakana.
static bool retreat(const NJDNode *node, int mora) {
    if (!node->pron || mora < 1) return false;
    const bool final = mora == node->mora_size;
    const auto *p=node->pron;
    char current[5]{}, previous[5]{};
    while (*p) {
        size_t len=(*p & 0x80)==0 ? 1 : (*p & 0xe0)==0xc0 ? 2 : (*p & 0xf0)==0xe0 ? 3 : 4;
        size_t n=0;
        while (n<len && p[n]) { current[n]=p[n]; ++n; }
        current[n]='\0'; p+=n;
        if (!match(current,"’") && std::strstr("ャュョァィゥェォヮ",current)==nullptr && --mora==0) {
            if (match(current,"ー") || match(current,"ッ") || match(current,"ン")) return true;
            if (final && node->next && node->next->chain_flag==1 && match(node->next->chain_rule,"C3")) {
                const auto size=std::strlen(node->pron);
                if (size>=3 && match(node->pron+size-3,"’")) return true;
                return match(current,"イ") && *previous && std::strstr("アカガサザタダナハバパマャヤラワ",previous);
            }
            break;
        }
        if (!match(current,"’")) std::memcpy(previous,current,sizeof(current));
    }
    return false;
}
typedef int (*PredictNani)(void *, const char **);
static bool postprocess(NJD &njd, void *context, PredictNani predict) {
    for (auto *a=njd.head;a;a=a->next) {
        if (match(a->pos,"フィラー") && a->acc>a->mora_size) a->acc=0;
        if (!match(a->orig,"何")) continue;
        auto *b=a->next;
        int nan=0;
        if (b) {
            if (match(a->pos_group1,"数") && match(a->read,"ナン") && a->chain_flag!=1 &&
                b->chain_flag==1 && match(b->pos_group2,"助数詞")) nan=1;
            else if (match(b->orig,"を") || match(b->orig,"が") || match(b->orig,"に") || match(b->orig,"も") ||
                     match(b->orig,"より") || match(b->orig,"する") || (match(b->string,"で") && match(b->ctype,"特殊・ダ"))) nan=0;
            else if (match(b->orig,"で") && match(b->pos_group1,"格助詞")) nan=1;
            else {
                const char *features[]={NJDNode_get_pos(b),NJDNode_get_pos_group1(b),NJDNode_get_pos_group2(b),
                    NJDNode_get_pron(b),NJDNode_get_ctype(b),NJDNode_get_cform(b)};
                nan=predict(context,features);
                if (nan<0) return false;
            }
        }
        NJDNode_set_pron(a,nan ? "ナン" : "ナニ");
        NJDNode_set_read(a,nan ? "ナン" : "ナニ");
    }
    auto *head=njd.head;
    int phase=0;
    for (auto *a=head;a;a=a->next) {
        if (a->chain_flag!=1) { head=a; phase=0; }
        const int at=head->acc-phase;
        if (at>0 && at<=a->mora_size && retreat(a,at)) --head->acc;
        phase+=a->mora_size;
    }
    bool after=false, active=false;
    for (auto *a=njd.head;a;a=a->next) {
        if (a==njd.head || a->chain_flag!=1) { head=a; phase=0; after=false; active=head->acc!=0; }
        if (!active) continue;
        if (after) {
            if (match(a->ctype,"特殊・マス")) head->acc=phase+(match(a->cform,"未然形") ? 2 : 1);
            else if (match(a->ctype,"特殊・ナイ")) head->acc=phase;
            else if (match(a->orig,"れる") || match(a->orig,"られる") || match(a->orig,"すぎる") ||
                     match(a->orig,"せる") || match(a->orig,"させる")) head->acc=phase+a->acc;
            else { active=false; continue; }
        } else if (head->acc<=phase+a->mora_size) after=true;
        phase+=a->mora_size;
    }
    return true;
}
// Apply pyopenjtalk-plus's phrase attachment rules before the C accent pass.
// These are morphological rules, independent of the spelling of the sentence.
static void attach(NJD &njd) {
    for (auto *a=njd.head; a; a=a->next) {
        auto *b=a->next;
        if (match(a->pos,"フィラー")) {
            a->chain_flag=0;
            if (b && match(b->pos,"名詞")) b->chain_flag=0;
        }
        if (!b) continue;
        if (match(b->ctype,"サ変・スル") &&
            (match(a->pos_group1,"サ変接続") || match(a->pos_group1,"格助詞") || match(a->pos_group1,"接続助詞") ||
             (match(a->pos,"名詞") && match(a->pos_group1,"一般")) || match(a->pos,"副詞"))) b->chain_flag=1;
        if (match(a->chain_rule,"P1") && (match(a->string,"お") || match(a->string,"御") || match(a->string,"ご"))) {
            if (b->acc==b->mora_size) b->acc=0;
            NJDNode_set_chain_rule(b,b->acc ? "C1" : "C4");
        }
        if (match(a->pos,"動詞") && match(b->pos,"動詞"))
            NJDNode_set_chain_rule(b,b->acc ? "C1" : "C4");
        if (a->acc>1 && a->acc==a->mora_size &&
            (match(a->cform,"連用形") || match(a->cform,"連用タ接続") || match(a->cform,"連用ゴザイ接続") || match(a->cform,"連用テ接続"))) --a->acc;
        if (match(b->string,"た") && (match(a->orig,"れる") || match(a->orig,"られる") || match(a->orig,"せる") ||
            match(a->orig,"させる") || match(a->orig,"ちゃう"))) NJDNode_set_chain_rule(b,"F2@1");
        if (match(a->pos,"形容詞") && (match(b->orig,"なる") || match(b->orig,"する"))) b->chain_flag=1;
    }
}

struct CtJTalk {
    Mecab m{};
    NJD n{};
    JPCommon jp{};
    CtJTalk() { Mecab_initialize(&m); NJD_initialize(&n); JPCommon_initialize(&jp); }
    ~CtJTalk() { JPCommon_clear(&jp); NJD_clear(&n); Mecab_clear(&m); }
};
extern "C" CtJTalk *ctjt_open(const char *dir, const char *dict) {
    CtJTalk *jt = new (std::nothrow) CtJTalk();
    if (jt && !Mecab_load_with_userdic(&jt->m,dir,dict)) { delete jt; return nullptr; }
    return jt;
}
extern "C" void ctjt_close(CtJTalk *jt) { delete jt; }
// Labels stay alive until the next analysis or ctjt_close.
extern "C" int ctjt_labels_v2(CtJTalk *jt, const char *text, char ***labels, void *context, PredictNani predict) {
    Mecab_refresh(&jt->m);
    NJD_refresh(&jt->n);
    JPCommon_refresh(&jt->jp);
    const auto bytes = std::strlen(text);
    if (bytes > 16384) return -1;
    char buf[65536];
    if (text2mecab(buf,sizeof(buf),text) != TEXT2MECAB_RESULT_SUCCESS) return -1;
    if (!Mecab_analysis(&jt->m,buf)) return -1;
    mecab2njd(&jt->n,Mecab_get_feature(&jt->m),Mecab_get_size(&jt->m));
    njd_set_pronunciation(&jt->n);
    attach(jt->n);
    njd_set_digit(&jt->n);
    njd_set_accent_phrase(&jt->n);
    njd_set_accent_type(&jt->n);
    njd_set_unvoiced_vowel(&jt->n);
    njd_set_long_vowel(&jt->n);
    if (!postprocess(jt->n,context,predict)) return -1;
    njd2jpcommon(&jt->jp,&jt->n);
    JPCommon_make_label(&jt->jp);
    *labels = JPCommon_get_label_feature(&jt->jp);
    return JPCommon_get_label_size(&jt->jp);
}
