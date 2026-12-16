package org.javaup.execute;
import org.javaup.ratelimit.extension.RateLimitScene;

/**
 * @description: 限流执行 接口
 **/
public interface RateLimitHandler {
   
    /**
     * 执行限流
     * @param voucherId 优惠券id
     * @param userId 用户id
     * @param scene 限流参数
     * */
    void execute(Long voucherId, Long userId, RateLimitScene scene);
}
