// Affiche les cartes graphiques dans le meme ordre que l'option -dev de whisper-cli.
#include "ggml-backend.h"
#include <cstdio>
static void silence(enum ggml_log_level, const char *, void *) {}
int main() {
    ggml_log_set(silence, nullptr);
    ggml_backend_load_all();
    int n = 0;
    for (size_t i = 0; i < ggml_backend_dev_count(); ++i) {
        ggml_backend_dev_t d = ggml_backend_dev_get(i);
        enum ggml_backend_dev_type t = ggml_backend_dev_type(d);
        if (t == GGML_BACKEND_DEVICE_TYPE_GPU || t == GGML_BACKEND_DEVICE_TYPE_IGPU)
            printf("GPU\t%d\t%d\t%s\n", n++, t == GGML_BACKEND_DEVICE_TYPE_IGPU ? 1 : 0,
                   ggml_backend_dev_description(d));
    }
    return 0;
}
