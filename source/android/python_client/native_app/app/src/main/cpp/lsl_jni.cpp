#include <jni.h>
#include <lsl_c.h>
#include <cstdint>
extern "C" {
JNIEXPORT jlong JNICALL Java_org_qaas_eyetracker_LslMarkers_nativeCreate(JNIEnv* env, jobject, jstring source) {
    const char* id=env->GetStringUTFChars(source,nullptr);
    auto info=lsl_create_streaminfo("EyeTracker_Markers","Markers",1,0,cft_string,id);
    env->ReleaseStringUTFChars(source,id);
    if(!info) return 0;
    auto channels=lsl_append_child(lsl_get_desc(info),"channels");
    lsl_append_child_value(lsl_append_child(channels,"channel"),"label","trigger");
    auto outlet=lsl_create_outlet(info,1,360);
    lsl_destroy_streaminfo(info);
    return reinterpret_cast<jlong>(outlet);
}
JNIEXPORT jboolean JNICALL Java_org_qaas_eyetracker_LslMarkers_nativePush(JNIEnv* env,jobject,jlong handle,jstring code,jdouble age) {
    auto outlet=reinterpret_cast<lsl_outlet>(handle);
    if(!outlet) return JNI_FALSE;
    const char* value=env->GetStringUTFChars(code,nullptr);
    const char* sample[]={value};
    int result=lsl_push_sample_strtp(outlet,sample,lsl_local_clock()-age,1);
    env->ReleaseStringUTFChars(code,value);
    return result==0 ? JNI_TRUE:JNI_FALSE;
}
JNIEXPORT void JNICALL Java_org_qaas_eyetracker_LslMarkers_nativeClose(JNIEnv*,jobject,jlong handle) {
    if(handle) lsl_destroy_outlet(reinterpret_cast<lsl_outlet>(handle));
}
}
